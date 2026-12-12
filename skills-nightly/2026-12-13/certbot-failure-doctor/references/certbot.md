# Certbot and Let's Encrypt reference

## Where things are

| Path | What |
|---|---|
| `/etc/letsencrypt/live/<name>/` | `fullchain.pem`, `privkey.pem`, `cert.pem`, `chain.pem`: symlinks to the newest files in `archive/<name>/`. Web servers point here. |
| `/etc/letsencrypt/archive/<name>/` | every issued version (`cert1.pem`, `cert2.pem`, ...) |
| `/etc/letsencrypt/renewal/<name>.conf` | how the certificate renews: authenticator, installer, webroot map, hooks, server |
| `/etc/letsencrypt/renewal-hooks/{pre,post,deploy}/` | scripts run for every certificate |
| `/var/log/letsencrypt/letsencrypt.log` | debug log of the last run; older runs are `.1` to `.9` |

Renewal runs twice a day from a systemd timer (`systemctl list-timers | grep certbot`, snap and most
packages) or `/etc/cron.d/certbot`. A certificate is renewed when it has less than 30 days left (or
earlier if the CA asks, ARI). Let's Encrypt certificates last 90 days today and are getting shorter, so
automation has to work without a person.

## Challenge types

| Type | How it proves control | Needs | Wildcards |
|---|---|---|---|
| HTTP-01 | Let's Encrypt fetches `http://<domain>/.well-known/acme-challenge/<token>` on port 80 | port 80 open from the whole internet; redirects allowed (to HTTP or HTTPS on 80/443) | no |
| DNS-01 | Let's Encrypt reads TXT `_acme-challenge.<domain>` | API access to the DNS provider (a DNS plugin) or a hook | yes |
| TLS-ALPN-01 | special certificate on port 443 | not supported by certbot's own plugins | no |

Let's Encrypt validates from several places in different countries; all of them must succeed. The
AAAA (IPv6) record is tried first when it exists.

## Authenticators and installers

| Plugin | Gets the certificate by | Installs it | Notes |
|---|---|---|---|
| `--nginx` | adding a temporary location to the matching server block | yes, edits the server block | needs `nginx -t` to pass and a `server_name` that matches |
| `--apache` | temporary vhost config | yes | needs `apachectl configtest` to pass |
| `--webroot -w <dir>` | writing the file to `<dir>/.well-known/acme-challenge/` | no: needs a deploy hook to reload | `<dir>` must be what the web server serves for that path |
| `--standalone` | starting its own server on port 80 | no | port 80 must be free during renewal |
| `--dns-<provider>` | creating the TXT record through the provider's API | no | snap: `sudo snap install certbot-dns-<provider>` |
| `--manual` | the user adds the file or TXT by hand | no | cannot renew unattended without `--manual-auth-hook` |

Change how a certificate renews by running `certonly` again with the same `--cert-name` and the new
plugin; when it succeeds certbot rewrites the renewal file. Do not edit renewal files while certbot runs.

## ACME error types

| `urn:ietf:params:acme:error:...` | Meaning |
|---|---|
| `unauthorized` | validation reached something, but not the right answer (404, 403, wrong TXT, wrong content) |
| `connection` | could not connect or fetch (timeout, refused, reset, TLS error after a redirect) |
| `dns` | DNS lookup failed (NXDOMAIN, SERVFAIL, timeout) |
| `caa` | CAA records forbid Let's Encrypt |
| `rateLimited` | a rate limit was hit; the message gives `retry after` |
| `rejectedIdentifier` | name not allowed (internal TLD, IP, blocked) |
| `malformed` | request not valid (often an old certbot) |
| `serverInternal` | problem at Let's Encrypt; retry later |
| `invalidContact`, `unsupportedContact` | bad e-mail address on the account |
| `badNonce` | retried automatically; repeated means a proxy is caching responses |

The `Detail:` line usually begins with the IP address Let's Encrypt connected to. Compare it with
`dig +short A <domain>` and `dig +short AAAA <domain>`, and with the server's own public address (from
the hosting panel, or `ip -br addr` on a server without NAT).

## Rate limits (Let's Encrypt, production)

| Limit | Value | How to recover |
|---|---|---|
| New certificates per exact set of names | 5 per 7 days | use the existing certificate; wait for the retry time |
| Failed validations per name per account | 5 per hour | fix the cause, test with `--dry-run` (staging), wait an hour |
| New certificates per registered domain | 50 per 7 days | fewer certificates with more names, or a wildcard |
| New orders per account | 300 per 3 hours | stop the loop that requests certificates |
| Accounts per IP | 10 per 3 hours | reuse `/etc/letsencrypt/accounts/` |

Renewals of an existing certificate are exempt from the per-domain limit but count for the exact-set
limit. The staging server (`--dry-run`, `--test-cert`) has much higher limits and issues untrusted
certificates; `certbot renew --dry-run` never replaces real files.

## nginx snippets

One folder for every HTTP-01 challenge, served before any redirect or application:

```nginx
server {
    listen 80;
    listen [::]:80;
    server_name example.com www.example.com;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/letsencrypt;
        default_type text/plain;
        allow all;
    }

    location / {
        return 301 https://$host$request_uri;
    }
}
```

```bash
sudo mkdir -p /var/www/letsencrypt/.well-known/acme-challenge
echo ok | sudo tee /var/www/letsencrypt/.well-known/acme-challenge/test
sudo nginx -t && sudo systemctl reload nginx
curl -i http://example.com/.well-known/acme-challenge/test    # from another machine: 200 and "ok"
sudo certbot certonly --webroot -w /var/www/letsencrypt --cert-name example.com -d example.com,www.example.com
```

Why `^~`: nginx checks regex locations after prefix ones, so `location ~ /\. { deny all; }` (hide
dotfiles) or `location ~ \.php$` would win over a plain `location /.well-known/`. A `^~` prefix
location stops the regex search.

Location order nginx uses: exact `=` match; longest prefix; if that prefix is `^~`, use it; otherwise the
first regex (`~`, `~*`) in file order that matches; otherwise the longest prefix.

Laravel, WordPress and similar sites send missing files to `index.php` (`try_files $uri $uri/
/index.php?$query_string;`); the application then answers 404 for a token it does not know. The file is
served only if it exists under that server's `root`.

`proxy_pass` sites (Node, Docker containers, Odoo) send everything to the application unless a location
for the challenge path comes first.

## Apache snippets

```apache
Alias /.well-known/acme-challenge/ /var/www/letsencrypt/.well-known/acme-challenge/
<Directory "/var/www/letsencrypt/.well-known/acme-challenge/">
    Require all granted
    Options None
    AllowOverride None
</Directory>
<Location "/.well-known/acme-challenge/">
    Require all granted
</Location>
```

`RewriteRule` to HTTPS is fine; a rewrite that sends everything to `index.php` must exclude the path:
`RewriteCond %{REQUEST_URI} !^/\.well-known/acme-challenge/`.

## Hooks

| Renewal file key / flag | Runs | Typical use |
|---|---|---|
| `pre_hook` / `--pre-hook` | before any certificate is renewed (once per run) | `systemctl stop nginx` for standalone |
| `post_hook` / `--post-hook` | after the run, renewed or not | `systemctl start nginx` |
| `deploy_hook` / `--deploy-hook` | once per certificate that was renewed | `systemctl reload nginx`, copy to another service |

Files in `/etc/letsencrypt/renewal-hooks/deploy/` run for every certificate; make them executable. With
`--nginx` or `--apache` the installer reloads the server itself. Services that read the certificate once
(Postfix, Dovecot, HAProxy with a combined PEM, Docker containers, Java keystores) need their own deploy hook.

## Port 80 and firewalls

```bash
sudo ss -ltnp | grep -E ':80 |:443 '           # what listens
sudo ufw status; sudo ufw allow 80/tcp           # Ubuntu
sudo firewall-cmd --add-service=http --permanent && sudo firewall-cmd --reload   # RHEL family
sudo iptables -S INPUT | grep -E 'dport 80|DROP'
```

Cloud providers have a second firewall (security group, network firewall) that must allow TCP 80 from
`0.0.0.0/0` and `::/0`. Home and some business internet connections block inbound 80; use DNS-01 there.
fail2ban or a country block can ban Let's Encrypt's validation addresses, which change and are not
published.

## DNS checks

```bash
dig +short A example.com
dig +short AAAA example.com          # an old or wrong AAAA record breaks HTTP-01
dig NS example.com                   # which provider really serves the zone
dig CAA example.com                  # must be empty or allow letsencrypt.org
dig +dnssec example.com              # SERVFAIL here = broken DNSSEC
dig TXT _acme-challenge.example.com @<each nameserver>
```

CAA record allowing Let's Encrypt: `example.com. CAA 0 issue "letsencrypt.org"`, and for wildcards
`example.com. CAA 0 issuewild "letsencrypt.org"`.

DNS-01: a wildcard plus the base name (`-d example.com -d '*.example.com'`) needs two TXT values at the
same `_acme-challenge.example.com`; the plugin adds both. Remove static TXT records left from manual
attempts. Raise `--dns-<provider>-propagation-seconds` (stored as `dns_<provider>_propagation_seconds` in
the renewal file) when the provider's nameservers update slowly. `_acme-challenge` can be a CNAME to a
zone the plugin is allowed to edit (delegated validation).

## Cloudflare

- Orange cloud (proxied): Let's Encrypt connects to a Cloudflare address. HTTP-01 works only if Cloudflare
  can reach the origin on the path and "Always Use HTTPS" or a page rule does not break it. DNS-01 with
  `certbot-dns-cloudflare` always works.
- 520: origin answered something invalid; 521: origin refused the connection; 522: connection to the
  origin timed out (firewall drops Cloudflare); 523: origin unreachable; 524: origin too slow; 525/526: TLS
  to the origin failed (SSL mode Full/Strict with a bad origin certificate).
- API token for the plugin: permissions Zone:DNS:Edit for the zone. Credentials file:

```ini
# /root/.secrets/cloudflare.ini  (chmod 600)
dns_cloudflare_api_token = <token>
```

## Installs

- Snap (recommended by certbot): `sudo snap install --classic certbot`; plugins for DNS are separate snaps
  and need `sudo snap set certbot trust-plugin-with-root=ok` first.
- Distribution packages are often old; `certbot-auto` is discontinued.
- Two installs (apt and snap) cause "plugin not installed" and two timers: `which -a certbot`.
- `certbot --version`; the debug log starts with the version and the command line arguments.

## Useful commands

```bash
sudo certbot certificates
sudo certbot renew --dry-run
sudo certbot renew --cert-name example.com --dry-run -v
sudo certbot certonly --cert-name example.com --webroot -w /var/www/letsencrypt -d example.com,www.example.com
sudo certbot delete --cert-name old.example.com
openssl s_client -connect example.com:443 -servername example.com </dev/null 2>/dev/null | openssl x509 -noout -dates -issuer
```

The last command shows the certificate the server is really serving: if it is older than the one in
`live/`, the web server was not reloaded.
