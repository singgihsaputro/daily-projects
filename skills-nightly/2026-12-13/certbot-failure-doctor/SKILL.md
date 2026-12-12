---
name: certbot-failure-doctor
description: Explains why certbot could not get or renew a Let's Encrypt certificate and gives the fix for that server. Reads `certbot renew` or `certonly` output, /var/log/letsencrypt/letsencrypt.log (plain or .gz), `certbot certificates`, the renewal files in /etc/letsencrypt/renewal/ and `nginx -T`. Names the cause per certificate - challenge file 404 or 403, port 80 timeout or refused, Cloudflare in front (52x), NXDOMAIN or SERVFAIL, wrong DNS-01 TXT record, CAA, rate limits with the retry time, standalone mode with port 80 taken, nginx -t failing, missing plugins - and with `nginx -T` traces which server block and location answers /.well-known/acme-challenge/ (redirects, deny rules, proxy_pass, webroot mismatch). Also flags expired or soon-expiring certificates, staging certificates and renewals that never reload the web server. Use when certbot fails, `renew --dry-run` reports failures, a Let's Encrypt certificate expired, or someone pastes "Some challenges have failed".
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Certbot Failure Doctor

`scripts/certbot_doctor.py` reads what certbot printed and says, per certificate, whether it renewed, was not
due or failed, why it failed and what to change on this server. It needs Python 3.8+ and nothing else, and
makes no network calls: it never contacts Let's Encrypt or the domains.

## What to collect

Ask for the first item; each of the others makes the answer more specific.

1. **What certbot said.** Either the console output or the debug log:
   - `sudo certbot renew --dry-run 2>&1 | tee renew.txt` (safe: uses the staging server, so it does not use up
     rate limits), or the output of the command that failed (`certbot certonly ...`, `certbot --nginx ...`).
   - `/var/log/letsencrypt/letsencrypt.log` (and the rotated `letsencrypt.log.1` ... files; `.gz` is fine).
     The debug log has the full ACME error, the plugins and the arguments used.
2. **The certificate list** (optional): `sudo certbot certificates > certificates.txt`. Adds expiry dates and
   staging certificates.
3. **The renewal files** (optional): `/etc/letsencrypt/renewal/<name>.conf`. Shows the authenticator, the
   webroot path, hooks and the ACME server for each certificate. They contain no private keys.
4. **The web server config** (optional, nginx): `sudo nginx -T > nginx-T.txt`. Lets the script follow
   http://domain/.well-known/acme-challenge/ through server blocks, redirects and locations.

If the user cannot share a domain name, the output is still useful with names replaced consistently.

## Run it

```bash
python3 scripts/certbot_doctor.py renew.txt certificates.txt /etc/letsencrypt/renewal/*.conf nginx-T.txt
sudo certbot renew --dry-run 2>&1 | python3 scripts/certbot_doctor.py -
python3 scripts/certbot_doctor.py /var/log/letsencrypt/letsencrypt.log --expect-ip 203.0.113.10
python3 scripts/certbot_doctor.py renew.txt --json
```

Files can be given in any order; each is recognised by its content. `--expect-ip` (repeatable) is the
server's public address: the script then says when Let's Encrypt connected somewhere else. Exit codes: `0`
nothing to fix, `1` problems found, `2` nothing recognisable was given (stderr says what was expected).

## What the report contains

- **Verdict**: the most urgent failure (the one whose certificate expires first) and its first fix.
- **Certificates** table: name, domains, authenticator, status (failed, renewed, not due, expired), expiry
  with days left, and the problem found.
- **Findings**, errors first, each with an explanation, the evidence lines from the input, and fixes with
  the certificate's own name, domains and paths filled in.

| Finding | What certbot printed | Usual cause |
|---|---|---|
| Challenge file 404 | `Invalid response from http://.../acme-challenge/...: 404` | webroot is not the folder the site serves, or the app handles the path |
| Challenge file 403 | `...: 403` | `location ~ /\.` deny rule, basic auth, WAF or country block |
| CDN in front | a Cloudflare address with 52x or a connection error | proxied record; use DNS-01 or grey cloud |
| Other HTTP error | `...: 500`, `...: 502` | app or proxy answering the path |
| Another server answered | `key authorization file ... did not match` | old IP, load balancer, cache |
| Port 80 timeout / refused / reset | `Timeout during connect`, `Connection refused` | firewall, nothing on port 80, IPv6 only half set up |
| No DNS record | `NXDOMAIN`, `no valid A records` | typo or missing record |
| DNS servers failing | `SERVFAIL`, timeout | broken DNSSEC after moving DNS |
| DNS-01 TXT | `No TXT record found`, `Incorrect TXT record` | propagation too short, stale TXT, wrong zone |
| CAA | `CAA record ... prevents issuance` | CAA allows another CA only |
| Rate limit | `too many certificates ...`, `too many failed authorizations` | repeated requests; gives the retry time |
| Standalone port 80 | `Could not bind TCP port 80` | nginx/Apache already on port 80 |
| nginx -t fails | `nginx: [emerg] ...` | config points at a deleted certificate |
| Plugin missing, lock, broken renewal file, live/ not symlinks, manual renewal, DNS API credentials, hook errors, certbot-auto | | |

From the renewal files and certificate list it also reports expired and soon-expiring certificates (the
failure that explains them gets the urgency), staging certificates still in use, standalone renewals that will
collide with the web server, and certificates renewed without any reload of the web server.

## How to use the result

1. Lead with the verdict in the user's terms: "api.tokosinar.example.com expires in 4 days; Let's Encrypt
   cannot reach port 80 on 198.51.100.24 - open port 80 in the firewall and the cloud security group."
2. Give the fixes from the findings as written; they already contain the certificate name, domains, webroot and
   nginx location. Prefer the first fix; the others are alternatives.
3. Always end with the check: `sudo certbot renew --cert-name <name> --dry-run`, before a real renewal, so a
   wrong fix does not use up the failed-validation rate limit (5 per hour per name).
4. If only the console output was given and the cause is a 404 or 403, ask for `nginx -T` (or the Apache
   vhost) and the renewal file: with them the script points at the exact block and folder.

`references/certbot.md` covers challenge types, every ACME error type, rate limits, the nginx/Apache snippets,
hooks, firewall and DNS checks, for questions the report does not answer.

## Limits

- It reads what certbot and nginx printed; it does not test the live server. Fixes are checked with
  `certbot renew --dry-run` and `curl` from outside, as the report says.
- The nginx trace models server_name matching, port 80/443 blocks, redirects and the usual location types
  (exact, prefix, `^~`, regex). `if` blocks, `map` variables and includes not shown by `nginx -T` are not
  followed. Apache configs are not parsed; Apache causes get general Apache fixes.
- Cloudflare is recognised by its published address ranges; other CDNs show up as plain HTTP errors.
- Rate limits are explained from the message; the script cannot see how many certificates were issued.
