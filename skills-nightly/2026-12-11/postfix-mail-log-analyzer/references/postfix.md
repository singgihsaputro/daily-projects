# Postfix log notes

## How one message appears in the log

Every accepted message gets a queue ID, and each Postfix service logs a line with it:

```
smtpd   4F2A11C0A3B: client=unknown[203.0.113.10], sasl_method=PLAIN, sasl_username=sari@toko.example
pickup  4F2A11C0A3B: uid=33 from=<noreply@toko.example>          (local submission, e.g. PHP mail(); uid 33 = www-data)
cleanup 4F2A11C0A3B: message-id=<...>
qmgr    4F2A11C0A3B: from=<sari@toko.example>, size=5123, nrcpt=1 (queue active)
smtp    4F2A11C0A3B: to=<budi@gmail.com>, relay=gmail-smtp-in.l.google.com[192.0.2.26]:25, delay=1.2,
        delays=0.05/0.01/0.5/0.6, dsn=2.0.0, status=sent (250 2.0.0 OK ...)
qmgr    4F2A11C0A3B: removed
```

- `status` is `sent`, `deferred` (temporary, Postfix retries), `bounced` (permanent, a bounce goes back to the
  sender) or `expired` (deferred too long, see `maximal_queue_lifetime`, 5 days by default).
- `delays=a/b/c/d`: time before the queue manager, in the queue manager, connection setup (DNS, TCP, TLS,
  HELO) and transmission. A large third value points at connection problems.
- `relay=none` means no connection was made at all (DNS failure, timeout, no route).
- Lines without a queue ID are about the service: `warning:`, `fatal:`, `connect to ...: Network is
  unreachable`, `NOQUEUE: reject:` (mail refused before it got a queue ID: inbound rejections).
- Newer Postfix versions can use long queue IDs (`enable_long_queue_ids = yes`), like `4Ywq2B0YJXz9vJq`.

## DSN codes that matter

| Code | Meaning |
|---|---|
| 4.4.1 | No answer from the host (connection timeout): port 25 blocked if it happens for every provider |
| 4.4.3 | DNS lookup failed temporarily (`Host not found, try again`): the server's resolver |
| 5.4.4 | Domain has no MX or A record: usually a typo in the address |
| 5.4.6 | Mail loops back to this server |
| 5.1.1 | Mailbox does not exist |
| 5.2.2 | Mailbox full |
| 5.3.4 / 5.2.3 | Message too big |
| 4.7.0, 4.7.28, 421 | Rate limited or temporarily blocked: Yahoo TSS04, Gmail 4.7.28 unusual rate |
| 5.7.1 | Policy: block list, spam, relay denied (read the text) |
| 5.7.25 | Gmail: no PTR for the sending IP (common on IPv6) |
| 5.7.26, 5.7.27 | Gmail: SPF/DKIM/DMARC failed |
| 5.7.708 | Microsoft: traffic not accepted from this IP |

## Settings used in the fixes

| Setting (main.cf) | Use |
|---|---|
| `relayhost = [smtp.relay.example]:587` | Send through a smarthost when port 25 is blocked |
| `smtp_sasl_auth_enable = yes`, `smtp_sasl_password_maps = hash:/etc/postfix/sasl_passwd` | Log in to the smarthost; run `postmap /etc/postfix/sasl_passwd` after editing |
| `smtp_tls_security_level = encrypt` | Require TLS to the smarthost |
| `inet_protocols = ipv4` | Stop using IPv6 when the server has no IPv6 route or PTR |
| `smtp_address_preference = ipv4` | Keep IPv6 but try IPv4 first |
| `smtp_destination_concurrency_limit`, `smtp_destination_rate_delay` | Slow down to a provider that throttles |
| `smtpd_sasl_path = private/auth` | Socket of the Dovecot auth service, relative to `/var/spool/postfix` |
| `myhostname` | Should equal the PTR name of the server IP, and resolve back to it |

Useful commands: `postqueue -p` (list queue), `postqueue -f` (retry now), `postcat -q <id>` (show a queued
message), `postsuper -d <id>` (delete one), `postsuper -h <id>` (hold), `postconf -n` (non-default
settings), `postfix check`, `postmap <file>` and `newaliases`.

## Authentication in short

- **SPF**: a TXT record on the sender domain listing the IPs allowed to send for it.
- **DKIM**: a signature added by the sending server (OpenDKIM or Rspamd as a milter); the public key is a
  TXT record at `<selector>._domainkey.<domain>`.
- **DMARC**: a TXT record at `_dmarc.<domain>` telling receivers what to do when neither SPF nor DKIM
  passes for the From domain. Gmail, Yahoo and Microsoft reject or junk mail that fails it. A server can
  never pass DMARC for a domain it does not control, such as a visitor's Gmail address in a contact form:
  put your own address in From and the visitor in Reply-To.
- **PTR**: reverse DNS of the sending IP, set by whoever owns the IP (the hosting provider's panel).

## Compromised sender signs

A mailbox or web script that suddenly sends to many domains, from many IPs, with a high bounce rate, often
after a run of `SASL LOGIN authentication failed` lines from the same IP. Order of work: change the password
or disable the script, delete its queued mail (`postqueue -p`, `postsuper -d`), add rate limits and
fail2ban, then ask block lists to delist the IP.
