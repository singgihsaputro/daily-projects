#!/usr/bin/env python3
"""Explain why certbot could not get or renew a Let's Encrypt certificate, and how to fix it.

Reads certbot's console output (`certbot renew`, `certbot certonly`, `--dry-run`), its debug log
(/var/log/letsencrypt/letsencrypt.log, plain or .gz), `certbot certificates`, the renewal files in
/etc/letsencrypt/renewal/*.conf and `nginx -T`, in any order. For each certificate it says whether it renewed,
was not due or failed, and why: challenge file not found (404) or denied (403), port 80 closed or refused,
a CDN such as Cloudflare in front, DNS records missing or broken, DNS-01 TXT records wrong, CAA, rate limits,
standalone mode with port 80 taken, a broken nginx config, missing plugins and hooks. With `nginx -T` it
shows which server and location block answers /.well-known/acme-challenge/ for each failing domain.

Usage:
  certbot_doctor.py renew.txt [letsencrypt.log] [certificates.txt] [renewal/*.conf] [nginx-T.txt] [--json]
  sudo certbot renew --dry-run 2>&1 | certbot_doctor.py -
Exit codes: 0 nothing to fix, 1 problems found, 2 no certbot output recognised.
"""
import argparse
import gzip
import ipaddress
import json
import os
import re
import sys
from collections import OrderedDict

SEP_RE = re.compile(r"^(?:- ){10,}-?\s*$")
DEBUG_RE = re.compile(r"^(?P<ts>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+:(?P<level>[A-Z]+):(?P<mod>[\w.]+):(?P<msg>.*)$")
PROCESSING_RE = re.compile(r"Processing /etc/letsencrypt/renewal/(?P<name>.+?)\.conf\b")
REQUEST_RE = re.compile(r"(?:Renewing an existing certificate|Simulating renewal of an existing certificate|"
                        r"Requesting a certificate|Simulating a certificate request|Obtaining a new certificate)"
                        r"(?: for (?P<domains>.+?))?\s*$")
AUTH_RE = re.compile(r"\(authenticator: (?P<auth>[\w-]+)\)")
PLUGINS_RE = re.compile(r"Plugins selected: Authenticator (?P<auth>[\w-]+), Installer (?P<inst>[\w-]+)")
REQ_AUTH_RE = re.compile(r"Requested authenticator (?P<auth>[\w-]+) and installer (?P<inst>[\w-]+)")
DOMAIN_RE = re.compile(r"^\s*Domain:\s*(?P<v>\S+)\s*$")
TYPE_RE = re.compile(r"^\s*Type:\s*(?P<v>\S+)\s*$")
DETAIL_RE = re.compile(r"^\s*Detail:\s*(?P<v>.+?)\s*$")
FAILED_RENEW_RE = re.compile(r"Failed to renew certificate (?P<name>\S+) with error: (?P<err>.+)$")
LIVE_RE = re.compile(r"^\s*/etc/letsencrypt/live/(?P<name>[^/\s]+)/\S+(?: expires on (?P<exp>[\d-]+))?\s*\((?P<st>\w+)\)")
VERSION_RE = re.compile(r"certbot version: (?P<v>[\d.]+)|^certbot (?P<v2>\d+\.\d+\.\d+)\s*$")
JSON_TYPE_RE = re.compile(r'"type":\s*"urn:ietf:params:acme:error:(?P<t>\w+)"')
JSON_DETAIL_RE = re.compile(r'"detail":\s*(?P<s>"(?:[^"\\]|\\.)*")')
JSON_VALUE_RE = re.compile(r'"value":\s*"(?P<v>[^"]+)"')
ARGS_RE = re.compile(r"Arguments: (?P<a>\[.*\])")
INVALID_RE = re.compile(r"Invalid response from (?P<url>\S+?)(?: \[[^\]]*\])?:? (?:(?P<code>\d{3})\b|\"(?P<body>.*))")
CERT_NAME_RE = re.compile(r"^\s*Certificate Name: (?P<v>\S+)", re.M)
CERT_DOMAINS_RE = re.compile(r"^\s*Domains: (?P<v>.+)$")
CERT_EXPIRY_RE = re.compile(r"^\s*Expiry Date: (?P<date>[\d-]+ [\d:]+)\S*\s*\((?P<state>VALID|INVALID): (?P<rest>[^)]+)\)")
RATE_RE = re.compile(r"too many (?:certificates|failed authorizations|new orders|registrations|requests)[^\n]*|"
                     r"Rate limit for '[^']+' reached|rateLimited", re.I)
RETRY_RE = re.compile(r"retry after (?P<t>\d{4}-\d{2}-\d{2}[ T][\d:]+(?: UTC)?)")
HINT_RE = re.compile(r"certbot|letsencrypt|acme-challenge|urn:ietf:params:acme|Let's Encrypt|/etc/letsencrypt|"
                     r"acme-v02|Some challenges have failed|Certificate Name:", re.I)

CLOUDFLARE_NETS = [ipaddress.ip_network(n) for n in (
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22", "141.101.64.0/18",
    "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20", "197.234.240.0/22", "198.41.128.0/17",
    "162.158.0.0/15", "104.16.0.0/13", "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
    "2400:cb00::/32", "2606:4700::/32", "2803:f800::/32", "2405:b500::/32", "2405:8100::/32",
    "2a06:98c0::/29", "2c0f:f248::/32")]

DOT_PATH = "/.well-known/acme-challenge/"

# cause id: (priority, title, explanation, fixes)
CAUSES = OrderedDict([
    ("port80_in_use", (1, "Standalone mode could not start: port 80 is already in use",
                       "This certificate renews with `--standalone`, which starts its own web server on port 80; the "
                       "web server already running there (nginx, Apache) holds the port.",
                       ["Switch the certificate to the web server's plugin: `sudo certbot certonly --nginx --cert-name "
                        "{name} -d {domains}` (or `--apache`, or `--webroot -w <folder>`). The renewal file is "
                        "rewritten when this succeeds.",
                        "Or keep standalone and free the port during renewal: add `pre_hook = systemctl stop nginx` "
                        "and `post_hook = systemctl start nginx` under `[renewalparams]` in "
                        "/etc/letsencrypt/renewal/{name}.conf.",
                        "Check: `sudo certbot renew --cert-name {name} --dry-run`."])),
    ("nginx_test_failed", (1, "The nginx plugin stopped because `nginx -t` fails",
                           "Before touching anything the nginx plugin checks the configuration with `nginx -t`; "
                           "it fails, so nothing was requested or renewed.",
                           ["Run `sudo nginx -t` and fix the line it names.",
                            "`cannot load certificate .../live/<name>/...`: a server block still uses a certificate "
                            "that was deleted or never issued. Remove or comment out those `ssl_certificate` lines "
                            "(or the whole server block), `sudo nginx -t`, then run certbot again.",
                            "Then `sudo certbot renew --dry-run`."])),
    ("apache_test_failed", (1, "The Apache plugin stopped because `apachectl configtest` fails",
                            "The Apache plugin checks the configuration first and stops when it is broken.",
                            ["Run `sudo apachectl configtest`, fix the file it names, then run certbot again."])),
    ("plugin_missing", (1, "The certbot plugin this certificate uses is not installed",
                        "The renewal file or command asks for a plugin (nginx, apache or a DNS provider) that this "
                        "certbot cannot load.",
                        ["Snap certbot: the nginx and apache plugins are built in; DNS plugins are separate: `sudo snap "
                         "set certbot trust-plugin-with-root=ok && sudo snap install certbot-dns-<provider>`.",
                         "apt certbot: `sudo apt install python3-certbot-nginx` (or `-apache`, `-dns-<provider>`).",
                         "Two certbots installed (apt and snap) often explain this: `which -a certbot`; keep the snap "
                         "one and remove the other."])),
    ("lock", (2, "Another certbot was running at the same time",
              "certbot takes a lock; a second run (a cron job and a systemd timer, or a manual run during the timer) "
              "stops.",
              ["Check for two schedules: `systemctl list-timers | grep certbot`, `/etc/cron.d/certbot` and root's "
               "crontab; keep one.",
               "If no certbot is running, a stale lock remains: `sudo find /etc/letsencrypt /var/lib/letsencrypt "
               "-name .certbot.lock` and remove it."])),
    ("conf_broken", (2, "A renewal configuration file is broken",
                     "certbot could not parse /etc/letsencrypt/renewal/<name>.conf, or the files it points to are "
                     "missing, so that certificate is skipped.",
                     ["`sudo certbot certificates` lists the broken ones.",
                      "If the certificate is still needed, issue it again with the same name (`certbot certonly "
                      "--cert-name <name> ...`); otherwise `sudo certbot delete --cert-name <name>`."])),
    ("symlink", (2, "The live/ files are not symlinks any more",
                 "/etc/letsencrypt/live/<name>/*.pem must be symlinks into archive/; copying /etc/letsencrypt without "
                 "keeping links (cp -r, rsync without -a) breaks renewal.",
                 ["Recreate the links to the newest numbered files in /etc/letsencrypt/archive/<name>/ (cert, chain, "
                  "fullchain, privkey), or copy the folder again with `cp -a` / `rsync -a`."])),
    ("manual_noninteractive", (2, "A certificate made with --manual cannot renew on its own",
                               "Certificates obtained with `--manual` (TXT record or file added by hand) need a person "
                               "or an auth hook at every renewal.",
                               ["Reissue it with a DNS plugin for your DNS provider (for example `--dns-cloudflare`), "
                                "which also handles wildcards: `sudo certbot certonly --dns-<provider> "
                                "--dns-<provider>-credentials <file> --cert-name <name> -d <domains>`.",
                                "Or give certbot `--manual-auth-hook` and `--manual-cleanup-hook` scripts."])),
    ("noninteractive", (3, "certbot asked a question nobody could answer",
                        "Run from cron or a timer, certbot needs every answer as a flag.",
                        ["Run the same command by hand once, or add the flags it asks for (`-m you@example.com "
                         "--agree-tos -n`)."])),
    ("dns_plugin", (2, "The DNS plugin could not change the DNS records",
                    "The DNS provider's API refused the credentials or could not find the zone for the domain.",
                    ["Check the credentials file named in the renewal file (permissions 600).",
                     "Cloudflare: an API token needs Zone:DNS:Edit (and Zone:Zone:Read) for this zone; the domain "
                     "must be in the same Cloudflare account. A Global API Key needs `dns_cloudflare_email` too.",
                     "Test: `sudo certbot renew --cert-name <name> --dry-run`."])),
    ("hook_failed", (4, "A pre, post or deploy hook failed",
                     "The certificate step may have worked, but a hook command returned an error.",
                     ["Run the hook command by hand (it is in the renewal file or the command line) and fix it.",
                      "A failing `systemctl reload nginx` usually means `nginx -t` fails."])),
    ("acme_unreachable", (2, "certbot could not reach the Let's Encrypt API",
                          "The outgoing HTTPS connection to acme-v02.api.letsencrypt.org failed.",
                          ["Test from the server: `curl -sI https://acme-v02.api.letsencrypt.org/directory`.",
                           "Check outbound firewall and proxy settings (`HTTPS_PROXY`), and the system clock "
                           "(`timedatectl`)."])),
    ("old_install", (3, "This certbot install is outdated",
                     "certbot-auto and old distribution packages are no longer maintained and fail against the "
                     "current Let's Encrypt API.",
                     ["Install the snap: `sudo apt remove certbot && sudo snap install --classic certbot && sudo ln "
                      "-sf /snap/bin/certbot /usr/bin/certbot`, then `sudo certbot renew --dry-run`."])),
    ("http_404", (5, "The challenge file was not found (404)",
                  "Let's Encrypt reached the server over HTTP and asked for "
                  "http://<domain>/.well-known/acme-challenge/<token>, but the server answered 404: the file certbot "
                  "wrote is not where the web server looks, or the application handles that path itself.",
                  [])),
    ("http_403", (5, "The challenge file was refused (403)",
                  "The server answered 403 for /.well-known/acme-challenge/: a rule that hides dot-folders, basic "
                  "auth, a firewall or country block, or file permissions.",
                  [])),
    ("cdn_proxy", (5, "A CDN or proxy in front of the server answered the challenge",
                   "The address Let's Encrypt connected to belongs to Cloudflare, so the request went through the "
                   "proxy and failed there (52x codes mean Cloudflare could not reach or talk to the server).",
                   ["Use DNS validation, which works behind the proxy (needs a Cloudflare API token in the credentials "
                    "file): `sudo certbot certonly --dns-cloudflare "
                    "--dns-cloudflare-credentials /root/.secrets/cloudflare.ini --cert-name <name> -d <domains>`.",
                    "Or make the origin answer on port 80 for the challenge path (Cloudflare 521: nothing listening; "
                    "522: firewall drops Cloudflare; 525/526: HTTPS to the origin fails).",
                    "Or switch the DNS record to DNS only (grey cloud) while issuing."])),
    ("http_status", (5, "The server answered the challenge with an error",
                     "Let's Encrypt reached a web server, but it answered an error code instead of the challenge "
                     "file.",
                     ["Fetch the URL yourself from outside: `curl -i http://<domain>/.well-known/acme-challenge/test`; "
                      "the response shows which server or application answers.",
                      "Serve the challenge path from disk before any proxy or application (see "
                      "references/certbot.md)."])),
    ("wrong_content", (5, "Another server answered the challenge",
                       "A server returned a file, but not the one certbot created: the domain points to another "
                       "machine (old IP, a second server behind a load balancer) or a cache served an old copy.",
                       ["Check where the domain points: `dig +short A <domain>` and `dig +short AAAA <domain>`.",
                        "Behind a load balancer every server must serve the same challenge folder (shared storage), "
                        "or use DNS validation."])),
    ("conn_timeout", (5, "Let's Encrypt could not connect to port 80 (timeout)",
                      "The connection to port 80 timed out: a firewall drops it, or the domain points to an address "
                      "that does not answer. Port 80 must be open for HTTP validation even if the site redirects "
                      "to HTTPS.",
                      ["Open port 80: `sudo ufw allow 80/tcp` (or firewalld/iptables), and inbound TCP 80 from "
                       "0.0.0.0/0 and ::/0 in the cloud security group or router.",
                       "Check where the domain points (`dig +short A <domain>`, `dig +short AAAA <domain>`) and test "
                       "from another network: `curl -I http://<domain>/`.",
                       "Home and some office connections block inbound port 80: use DNS validation instead."])),
    ("conn_refused", (5, "Nothing accepted the connection on port 80",
                      "The server answered with a refusal: no program listens on port 80 at that address (the web "
                      "server only listens on 443, on IPv4 only, or certbot's standalone server did not run).",
                      ["Make the web server listen on port 80 for this domain (`listen 80;` and `listen [::]:80;` in "
                       "nginx); a redirect to HTTPS is fine.",
                       "Check: `sudo ss -ltnp | grep ':80 '`."])),
    ("conn_reset", (5, "The connection to port 80 was reset",
                    "Something between Let's Encrypt and the server (firewall, intrusion prevention, fail2ban, the "
                    "hosting provider) reset the connection.",
                    ["Check firewall and IPS rules for port 80, and that Let's Encrypt's validation servers are not "
                     "banned; they validate from several countries.",
                     "If the network cannot be changed, use DNS validation."])),
    ("conn_other", (5, "Let's Encrypt could not fetch the challenge",
                    "The validation request failed before an HTTP answer came back.",
                    ["Test from outside: `curl -iv http://<domain>/.well-known/acme-challenge/test`."])),
    ("dns_missing", (5, "The domain has no DNS record",
                     "Let's Encrypt found no A or AAAA record (NXDOMAIN): a typo in `-d`, a record never created, "
                     "or a new domain whose nameservers are not set yet.",
                     ["Check: `dig +short A <domain>` and `dig +short AAAA <domain>`; create the record, or remove the "
                      "name from the certificate: `sudo certbot certonly --cert-name <name> -d <remaining domains>`."])),
    ("dns_broken", (5, "The domain's DNS servers failed (SERVFAIL or timeout)",
                    "Let's Encrypt asked the domain's nameservers and got an error or no answer. Usually DNSSEC is "
                    "broken (a DS record left at the registrar after moving DNS) or a nameserver is down.",
                    ["Check: `dig +dnssec <domain>`, `dig CAA <domain>` and `dig NS <domain>`; all must answer "
                     "without SERVFAIL.",
                     "After moving DNS to another provider, remove the old DS record at the registrar or publish the "
                     "new one."])),
    ("dns01_txt", (5, "The DNS TXT record was wrong or not visible yet",
                   "With DNS validation Let's Encrypt reads _acme-challenge.<domain>; it found no record or a value "
                   "that did not match. Usually the DNS change had not reached all nameservers, an old TXT record from "
                   "a manual attempt is still there, or the plugin changed a different zone.",
                   ["Wait longer for propagation: `--dns-<provider>-propagation-seconds 60` (the renewal file keeps "
                    "it as `dns_<provider>_propagation_seconds`).",
                    "Delete old static TXT records at `_acme-challenge.<domain>`; a domain plus its wildcard needs two "
                    "TXT values at the same name, which the plugin creates itself.",
                    "Check the zone the domain is really served from: `dig NS <domain>` must show the provider the "
                    "plugin uses; a CNAME at `_acme-challenge` must point to a zone the plugin can edit."])),
    ("caa", (5, "A CAA record does not allow Let's Encrypt",
             "The domain publishes CAA records that list other certificate authorities only.",
             ["Add `<domain>. CAA 0 issue \"letsencrypt.org\"` (and `0 issuewild \"letsencrypt.org\"` for wildcards), "
              "then retry. Check with `dig CAA <domain>`."])),
    ("rate_limit", (3, "A Let's Encrypt rate limit was hit",
                    "Let's Encrypt refuses new orders for a while after too many certificates or failed attempts.",
                    [])),
    ("rejected_identifier", (5, "Let's Encrypt will not issue for this name",
                             "The name is not a public domain Let's Encrypt can validate (an IP address, an internal "
                             "name such as .local or .lan, a typo, or a blocked name).",
                             ["Use a public domain name, or an internal CA for internal names."])),
    ("acme_server", (6, "Let's Encrypt had a temporary problem",
                     "The API answered a server error or asked to slow down.",
                     ["Retry later; scheduled renewals retry twice a day on their own."])),
    ("account", (3, "The ACME account was refused",
                 "Let's Encrypt refused the account or its contact address.",
                 ["Use a real e-mail address in `-m` (example.com addresses are refused), or register again with "
                  "`sudo certbot register -m <email> --agree-tos`."])),
    ("other_acme", (7, "Let's Encrypt refused the request",
                    "The certificate authority returned an error this script has no specific advice for.",
                    ["Read the detail lines in order; run again with `-v` for more."])),
])

LOCAL_RULES = [
    ("port80_in_use", re.compile(r"Could not bind TCP port 80|Problem binding to port 80|port 80 .*already in use", re.I)),
    ("nginx_test_failed", re.compile(r"Error while running nginx(?: -c \S+)? -t|nginx plugin is not working|"
                                     r"nginx: \[emerg\]")),
    ("apache_test_failed", re.compile(r"Error while running apache2?ctl configtest|apache plugin is not working|"
                                      r"Syntax error on line \d+ of")),
    ("plugin_missing", re.compile(r"plugin does not appear to be installed|The requested \S+ plugin does not appear|"
                                  r"Could not choose appropriate plugin|no such plugin|unrecognized arguments: --dns")),
    ("lock", re.compile(r"Another instance of Certbot is already running")),
    ("conf_broken", re.compile(r"Renewal configuration file \S+ (?:is broken|produced an unexpected error)|"
                               r"\(parsefail\)|parse failure\(s\)(?<!0 parse failure\(s\))")),
    ("symlink", re.compile(r"expected \S+ to be a symlink")),
    ("manual_noninteractive", re.compile(r"authentication script must be provided with --manual-auth-hook|"
                                         r"manual plugin is not working")),
    ("noninteractive", re.compile(r"Missing command line flag or config entry for this setting")),
    ("dns_plugin", re.compile(r"Unable to determine zone identifier|Error determining zone_id|Cloudflare API error|"
                              r"Error communicating with the \S+ API|Invalid request headers|"
                              r"Unable to find a .* zone for|dns_\w+_(?:api_token|credentials|email|api_key).* "
                              r"(?:missing|required)|Error parsing credentials configuration")),
    ("hook_failed", re.compile(r"Hook '[^']+' (?:for \S+ )?ran with error|(?:pre|post|deploy|renew)-hook command .*"
                               r"returned error code|Error output from (?:pre|post|deploy|renew)-?hook")),
    ("acme_unreachable", re.compile(r"Failed to establish a new connection|Max retries exceeded with url: /directory|"
                                    r"certificate verify failed|Name or service not known.*acme|"
                                    r"Temporary failure in name resolution")),
    ("old_install", re.compile(r"certbot-auto|Your system is not supported by certbot-auto|DistributionNotFound")),
]


class InputError(Exception):
    pass


def open_text(path):
    if path == "-":
        data = sys.stdin.buffer.read()
    else:
        try:
            with open(path, "rb") as fh:
                data = fh.read()
        except (IOError, OSError) as e:
            raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError) as e:
            raise InputError("%s looks gzipped but cannot be decompressed: %s" % (path, e))
    return data.decode("utf-8", "replace")


def split_domains(s):
    s = s.strip().rstrip(".")
    parts = re.split(r",\s*(?:and\s+)?|\s+and\s+", s)
    return [p.strip() for p in parts if p.strip()]


def ip_of(detail):
    m = re.match(r"^(?P<ip>[0-9a-fA-F:.]+): (?P<rest>.*)$", detail)
    if not m:
        return None, detail
    try:
        return ipaddress.ip_address(m.group("ip")), m.group("rest")
    except ValueError:
        return None, detail


def is_cloudflare(ip):
    return ip is not None and any(ip.version == n.version and ip in n for n in CLOUDFLARE_NETS)


def classify(ptype, detail):
    """Map an ACME problem (type, detail) to a cause id and extracted facts."""
    t = (ptype or "").split(":")[-1]
    ip, rest = ip_of(detail)
    facts = {"ip": str(ip) if ip else None, "ipv6": bool(ip and ip.version == 6), "cloudflare": is_cloudflare(ip)}
    m = INVALID_RE.search(rest)
    if m:
        facts["url"] = m.group("url")
        facts["code"] = int(m.group("code")) if m.group("code") else None
    if RATE_RE.search(detail) or t == "rateLimited":
        return "rate_limit", facts
    if t == "caa" or "CAA record" in detail:
        return "caa", facts
    if t == "rejectedIdentifier" or re.search(r"Cannot issue for|Policy forbids|does not end with a valid public "
                                              r"suffix|Domain name contains an invalid character|not a valid "
                                              r"(?:domain|identifier)", detail):
        return "rejected_identifier", facts
    if re.search(r"TXT record", detail) or "_acme-challenge." in detail:
        return "dns01_txt", facts
    if t == "dns" or detail.startswith("DNS problem") or "no valid A records" in detail:
        if re.search(r"NXDOMAIN|no valid A(?:AAA)? records|No valid IP addresses", detail):
            return "dns_missing", facts
        return "dns_broken", facts
    if facts["cloudflare"] and (facts.get("code") in (520, 521, 522, 523, 524, 525, 526, 530) or t == "connection"):
        return "cdn_proxy", facts
    if "key authorization file from the server did not match" in detail or "did not match this challenge" in detail:
        return "wrong_content", facts
    if facts.get("code") == 404:
        return "http_404", facts
    if facts.get("code") == 403:
        return "http_403", facts
    if facts.get("code") or m:
        return ("cdn_proxy" if facts["cloudflare"] else "http_status"), facts
    if "Timeout during connect" in detail or "Timeout after connect" in detail or "i/o timeout" in detail:
        return "conn_timeout", facts
    if "Connection refused" in detail:
        return "conn_refused", facts
    if "Connection reset" in detail:
        return "conn_reset", facts
    if t == "connection" or "Fetching http" in detail or "Error getting validation data" in detail:
        return "conn_other", facts
    if t in ("serverInternal", "badNonce") or re.search(r"Service busy|try again later|503 Service", detail):
        return "acme_server", facts
    if t in ("invalidContact", "unsupportedContact", "accountDoesNotExist"):
        return "account", facts
    return "other_acme", facts


class Cert(object):
    def __init__(self, name):
        self.name = name
        self.domains = []
        self.status = None          # failed, renewed, not_due, requested
        self.error = None
        self.expiry = None
        self.valid = None
        self.days = None
        self.test_cert = False
        self.authenticator = None
        self.installer = None
        self.conf = None
        self.not_due_until = None


class Doctor(object):
    def __init__(self):
        self.files = []
        self.certs = OrderedDict()
        self.problems = []
        self.local = []
        self.hints = []
        self.version = None
        self.install = None
        self.args_domains = []
        self.nginx = None
        self.lines = 0
        self.first_ts = None
        self.last_ts = None
        self.dry_run = False
        self.have_list = False

    def cert(self, name):
        if name not in self.certs:
            self.certs[name] = Cert(name)
        return self.certs[name]

    # -- certbot console output and debug log ------------------------------------------------------------
    def feed_log(self, text, fname):
        cur = None
        auth = None
        inst = None
        pending = {}
        json_domain = None
        json_type = None
        section = None
        expect_error = False
        found = 0
        for i, raw in enumerate(text.splitlines(), 1):
            self.lines += 1
            line = raw.rstrip()
            m = DEBUG_RE.match(line)
            if m:
                self.first_ts = self.first_ts or m.group("ts")
                self.last_ts = m.group("ts")
                line = m.group("msg")
                if line.startswith("Notifying user: "):
                    line = line[len("Notifying user: "):]
            s = line.strip()
            if not s or SEP_RE.match(s):
                section = None if not s else section
                continue
            loc = (fname, i)
            m = VERSION_RE.search(s)
            if m:
                self.version = m.group("v") or m.group("v2")
            if "/snap/certbot/" in s:
                self.install = "snap"
            elif "/usr/lib/python3/dist-packages/certbot" in s and not self.install:
                self.install = "distribution package"
            m = ARGS_RE.search(s)
            if m:
                ds = re.findall(r"'-d', '([^']+)'|'--domains?', '([^']+)'", m.group("a"))
                self.args_domains += [a or b for a, b in ds]
            if "dry-run" in s or "Simulating" in s or "simulated renewals" in s:
                self.dry_run = True

            m = PROCESSING_RE.search(s)
            if m:
                cur = self.cert(m.group("name"))
                auth = inst = None
                section = None
                found += 1
                continue
            m = REQUEST_RE.search(s)
            if m and m.group("domains"):
                doms = split_domains(m.group("domains"))
                if cur is None or cur.name not in doms:
                    cur = self.cert(doms[0].lstrip("*."))
                for d in doms:
                    if d not in cur.domains:
                        cur.domains.append(d)
                cur.status = cur.status or "requested"
                found += 1
                continue
            m = AUTH_RE.search(s) or PLUGINS_RE.search(s) or REQ_AUTH_RE.search(s)
            if m:
                auth = m.group("auth")
                inst = m.groupdict().get("inst")
                if cur is not None:
                    cur.authenticator = cur.authenticator or auth
                    if inst and inst != "None":
                        cur.installer = cur.installer or inst
            if s == "Certificate not yet due for renewal" and cur is not None:
                cur.status = "not_due"
                continue
            if re.match(r"(?:Successfully received certificate|Congratulations! Your certificate and chain have been "
                        r"saved|Congratulations, all (?:simulated )?renewals succeeded)", s) and cur is not None \
                    and section is None:
                cur.status = "renewed"
            m = FAILED_RENEW_RE.search(s)
            if m:
                c = self.cert(m.group("name"))
                c.status = "failed"
                c.error = m.group("err").strip()
                self.match_local(c.error, loc, c)
                found += 1
                continue

            # summary lists
            if re.match(r"The following (?:simulated )?renewals failed:|All (?:simulated )?renewals failed\.", s):
                section = "failed"
                continue
            if re.match(r"(?:The following (?:simulated )?renewals succeeded:|Congratulations, all (?:simulated )?"
                        r"renewals succeeded)", s):
                section = "renewed"
                continue
            if s.startswith("The following certificates are not due for renewal yet"):
                section = "not_due"
                continue
            m = LIVE_RE.match(line)
            if m and section:
                c = self.cert(m.group("name"))
                c.status = section
                if m.group("exp"):
                    c.not_due_until = m.group("exp")
                found += 1
                continue

            # problem blocks
            m = DOMAIN_RE.match(line)
            if m:
                pending = {"domain": m.group("v"), "loc": loc}
                continue
            m = TYPE_RE.match(line)
            if m and pending:
                pending["type"] = m.group("v")
                continue
            m = DETAIL_RE.match(line)
            if m:
                self.add_problem(pending.get("domain"), pending.get("type"), m.group("v"), pending.get("loc") or loc,
                                 cur, auth)
                pending = {}
                found += 1
                continue
            if s.startswith("Hint: "):
                self.hints.append(s[6:])
                continue

            # ACME JSON in the debug log
            m = JSON_VALUE_RE.search(s)
            if m and '"value"' in s:
                json_domain = m.group("v")
            m = JSON_TYPE_RE.search(s)
            if m:
                json_type = m.group("t")
                continue
            m = JSON_DETAIL_RE.search(s)
            if m and json_type:
                try:
                    detail = json.loads(m.group("s"))
                except ValueError:
                    detail = m.group("s").strip('"')
                self.add_problem(json_domain, json_type, detail, loc, cur, auth)
                json_type = None
                found += 1
                continue

            if s == "An unexpected error occurred:":
                expect_error = True
                continue
            if expect_error:
                expect_error = False
                if RATE_RE.search(s):
                    self.add_problem(None, "rateLimited", s, loc, cur, auth)
                    found += 1
                    continue
                if not self.match_local(s, loc, cur):
                    self.add_problem(None, "", s, loc, cur, auth)
                found += 1
                continue
            if RATE_RE.search(s) and ("Error creating new order" in s or "retry after" in s or "rateLimited" in s):
                self.add_problem(None, "rateLimited", s, loc, cur, auth)
                found += 1
                continue
            if self.match_local(s, loc, cur):
                found += 1
        return found

    def match_local(self, s, loc, cert):
        for cid, rx in LOCAL_RULES:
            if rx.search(s):
                if cid == "nginx_test_failed" and "nginx: [emerg]" not in s and any(
                        x["cause"] == cid and x["cert"] == (cert.name if cert else None) for x in self.local):
                    return True
                self.local.append({"cause": cid, "line": s[:400], "loc": loc, "cert": cert.name if cert else None})
                if cert is not None and cert.status in (None, "requested"):
                    cert.status = "failed"
                return True
        return False

    def add_problem(self, domain, ptype, detail, loc, cert, auth):
        detail = detail.strip()
        for p in self.problems:
            if p["detail"] == detail and p["domain"] == domain:
                return
        if domain is None and cert is not None and cert.domains:
            domain = cert.domains[0]
        cause, facts = classify(ptype, detail)
        if cert is not None and cert.status in (None, "requested"):
            cert.status = "failed"
        self.problems.append({"domain": domain, "type": (ptype or "").split(":")[-1], "detail": detail,
                              "cause": cause, "facts": facts, "loc": loc,
                              "cert": cert.name if cert else None, "authenticator": auth})

    # -- certbot certificates ------------------------------------------------------------------------------
    def feed_certificates(self, text):
        cur = None
        n = 0
        for line in text.splitlines():
            m = CERT_NAME_RE.match(line)
            if m:
                cur = self.cert(m.group("v"))
                self.have_list = True
                n += 1
                continue
            if cur is None:
                continue
            m = CERT_DOMAINS_RE.match(line)
            if m:
                cur.domains = m.group("v").split()
                continue
            m = CERT_EXPIRY_RE.match(line)
            if m:
                cur.expiry = m.group("date")
                rest = m.group("rest")
                cur.valid = m.group("state") == "VALID"
                dm = re.search(r"(-?\d+) days?", rest)
                if dm:
                    cur.days = int(dm.group(1))
                elif "EXPIRED" in rest:
                    cur.days = -1
                if "TEST_CERT" in rest:
                    cur.test_cert = True
                if "REVOKED" in rest:
                    cur.valid = False
        return n

    # -- renewal/*.conf ------------------------------------------------------------------------------------
    def feed_renewal(self, text, fname):
        name = os.path.basename(fname)
        name = name[:-5] if name.endswith(".conf") else name
        m = re.search(r"^archive_dir = .*/archive/(\S+)$", text, re.M)
        if m:
            name = m.group(1)
        conf = {"webroot_map": OrderedDict(), "params": OrderedDict()}
        sec = None
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("[[") or s.startswith("["):
                sec = s.strip("[]")
                continue
            if "=" not in s:
                continue
            k, v = [x.strip() for x in s.split("=", 1)]
            if sec == "webroot_map":
                conf["webroot_map"][k] = v
            elif sec == "renewalparams":
                conf["params"][k] = v
            else:
                conf[k] = v
        c = self.cert(name)
        c.conf = conf
        c.authenticator = conf["params"].get("authenticator") or c.authenticator
        c.installer = conf["params"].get("installer") or c.installer
        if not c.domains and conf["webroot_map"]:
            c.domains = list(conf["webroot_map"])
        return 1


# -- nginx -T ---------------------------------------------------------------------------------------------
def nginx_tokens(text):
    i, n = 0, len(text)
    fname = None
    while i < n:
        c = text[i]
        if c == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            m = re.match(r"# configuration file (.+?):\s*$", text[i:j])
            if m:
                fname = m.group(1)
            i = j
            continue
        if c.isspace():
            i += 1
            continue
        if c in "{};":
            yield c, fname
            i += 1
            continue
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            yield text[i + 1:j], fname
            i = j + 1
            continue
        j = i
        while j < n and not text[j].isspace() and text[j] not in "{};" and not (text[j] == "#" and j == i):
            j += 1
        yield text[i:j], fname
        i = j


def nginx_parse(text):
    root = []
    stack = [root]
    words = []
    for tok, fname in nginx_tokens(text):
        if tok == ";":
            if words:
                stack[-1].append({"name": words[0], "args": words[1:], "block": None, "file": fname})
            words = []
        elif tok == "{":
            node = {"name": words[0] if words else "", "args": words[1:], "block": [], "file": fname}
            stack[-1].append(node)
            stack.append(node["block"])
            words = []
        elif tok == "}":
            if len(stack) > 1:
                stack.pop()
            words = []
        else:
            words.append(tok)
    return root


def nginx_servers(tree):
    out = []

    def walk(nodes):
        for nd in nodes:
            if nd["block"] is None:
                continue
            if nd["name"] == "server":
                out.append(nd)
            else:
                walk(nd["block"])
    walk(tree)
    return out


def server_info(nd):
    info = {"names": [], "ports": [], "default": False, "root": None, "return": None, "locations": [],
            "file": nd["file"]}
    for d in nd["block"]:
        if d["name"] == "server_name":
            info["names"] += d["args"]
        elif d["name"] == "listen" and d["args"]:
            a = d["args"][0]
            m = re.search(r"(\d+)$", a)
            port = int(m.group(1)) if m else 80
            info["ports"].append(port)
            if "default_server" in d["args"] or "default" in d["args"]:
                info["default"] = True
        elif d["name"] == "root" and d["args"]:
            info["root"] = d["args"][0]
        elif d["name"] == "return" and d["args"]:
            info["return"] = " ".join(d["args"])
        elif d["name"] == "location" and d["block"] is not None:
            args = d["args"]
            mod, path = ("", args[0]) if len(args) == 1 else (args[0], args[1] if len(args) > 1 else "")
            inner = {x["name"]: x["args"] for x in d["block"] if x["block"] is None}
            info["locations"].append({"mod": mod, "path": path, "dirs": inner})
    if not info["ports"]:
        info["ports"] = [80]
    return info


def name_matches(names, domain):
    for n in names:
        if n == domain:
            return 3
    for n in names:
        if n.startswith("*.") and domain.endswith(n[1:]):
            return 2
        if n.startswith(".") and (domain == n[1:] or domain.endswith(n)):
            return 2
    for n in names:
        if n.startswith("~"):
            try:
                if re.search(n[1:], domain):
                    return 1
            except re.error:
                continue
    return 0


def pick_location(info, path):
    exact = [l for l in info["locations"] if l["mod"] == "=" and l["path"] == path]
    if exact:
        return exact[0]
    prefixes = [l for l in info["locations"] if l["mod"] in ("", "^~") and path.startswith(l["path"])]
    best = max(prefixes, key=lambda l: len(l["path"])) if prefixes else None
    if best and best["mod"] == "^~":
        return best
    for l in info["locations"]:
        if l["mod"] in ("~", "~*"):
            try:
                if re.search(l["path"], path, re.I if l["mod"] == "~*" else 0):
                    return l
            except re.error:
                continue
    return best


class Nginx(object):
    def __init__(self, text):
        self.servers = [server_info(s) for s in nginx_servers(nginx_parse(text))]

    def server_for(self, domain, port):
        cands = [s for s in self.servers if port in s["ports"]]
        scored = sorted(((name_matches(s["names"], domain), k, s) for k, s in enumerate(cands)),
                        key=lambda x: (-x[0], x[1]))
        if scored and scored[0][0] > 0:
            return scored[0][2], True
        default = [s for s in cands if s["default"]] or cands[:1]
        return (default[0] if default else None), False

    def view(self, domain):
        """Describe what answers http://domain/.well-known/acme-challenge/<token>."""
        path = DOT_PATH + "token"
        srv, named = self.server_for(domain, 80)
        steps = []
        if srv is None:
            return {"answered_by": None, "steps": ["No nginx server block listens on port 80."], "root": None,
                    "deny": False, "proxy": None}
        where = "server_name %s" % " ".join(srv["names"][:3]) if named else "the default server (no server_name " \
                                                                             "matches %s)" % domain
        steps.append("Port 80: %s (%s)" % (where, srv["file"] or "nginx -T"))
        loc = pick_location(srv, path)
        redirect = (loc and "return" in loc["dirs"] and loc["dirs"]["return"][:1] in (["301"], ["302"], ["307"],
                                                                                      ["308"])) or (
            loc is None and srv["return"] and srv["return"].split()[0] in ("301", "302", "307", "308"))
        if redirect:
            target = " ".join(loc["dirs"]["return"]) if loc and "return" in loc["dirs"] else srv["return"]
            steps.append("It redirects (`return %s`); Let's Encrypt follows the redirect to HTTPS" % target)
            srv2, named2 = self.server_for(domain, 443)
            if srv2 is not None:
                srv = srv2
                steps.append("Port 443: %s" % ("server_name %s" % " ".join(srv["names"][:3]) if named2 else
                                               "the default server"))
                loc = pick_location(srv, path)
        res = {"answered_by": srv["names"][:3], "steps": steps, "root": None, "deny": False, "proxy": None,
               "location": None}
        if loc is not None:
            label = ("location %s %s" % (loc["mod"], loc["path"])).replace("  ", " ")
            res["location"] = label
            d = loc["dirs"]
            if "deny" in d and d["deny"][:1] == ["all"]:
                res["deny"] = True
                steps.append("`%s` matches /.well-known/acme-challenge/ and has `deny all` (403)" % label)
            if "proxy_pass" in d:
                res["proxy"] = d["proxy_pass"][0]
                steps.append("`%s` passes the request to `proxy_pass %s`: the application answers, not the files "
                             "on disk" % (label, d["proxy_pass"][0]))
            if "alias" in d:
                res["root"] = d["alias"][0].rstrip("/") + "/<token>"
                steps.append("`%s` uses `alias %s`" % (label, d["alias"][0]))
            elif "root" in d:
                res["root"] = d["root"][0]
            if "try_files" in d and not res["proxy"]:
                tf = d["try_files"]
                if tf and not tf[-1].startswith("="):
                    steps.append("`%s` falls back to `%s` when the file is missing, so the application answers" %
                                 (label, tf[-1]))
        if res["root"] is None and not res["proxy"]:
            res["root"] = srv["root"]
        if res["root"] and not res["proxy"] and not res["deny"]:
            steps.append("Files are served from `%s`" % res["root"])
        return res


def detect(text):
    if re.search(r"^\[renewalparams\]", text, re.M):
        return "renewal"
    if re.search(r"^\s*server\s*\{", text, re.M) and "server_name" in text and not CERT_NAME_RE.search(text):
        return "nginx"
    return "log"


def analyse(paths):
    doc = Doctor()
    recognised = 0
    for p in paths:
        text = open_text(p)
        kind = detect(text)
        if kind == "renewal":
            doc.feed_renewal(text, p)
            doc.files.append({"file": p, "type": "renewal conf"})
            recognised += 1
        elif kind == "nginx":
            doc.nginx = Nginx(text)
            doc.files.append({"file": p, "type": "nginx -T", "servers": len(doc.nginx.servers)})
            recognised += 1
        else:
            n_certs = doc.feed_certificates(text) if CERT_NAME_RE.search(text) else 0
            n_log = doc.feed_log(text, p)
            typ = "certbot certificates" if n_certs and not n_log else "certbot output"
            if DEBUG_RE.match(text.lstrip()[:200].split("\n")[0]):
                typ = "certbot debug log"
            doc.files.append({"file": p, "type": typ})
            if n_certs or n_log or (HINT_RE.search(text) and doc.local):
                recognised += 1
            elif not HINT_RE.search(text):
                doc.files[-1]["type"] = "not recognised"
    if not recognised:
        raise InputError("No certbot output recognised in %s. Expected the output of `sudo certbot renew` (or "
                         "`--dry-run`), /var/log/letsencrypt/letsencrypt.log, `sudo certbot certificates`, files from "
                         "/etc/letsencrypt/renewal/ or `sudo nginx -T`." % ", ".join(paths))
    return build(doc)


def fmt_domains(ds, n=4):
    ds = [d for d in ds if d]
    return ", ".join(ds[:n]) + (" and %d more" % (len(ds) - n) if len(ds) > n else "")


def tailored_fixes(cause, cert, domains, doc, views):
    name = cert.name if cert else "<name>"
    auth = (cert.authenticator if cert else None) or "webroot"
    dom = domains[0] if domains else "<domain>"
    conf = cert.conf if cert else None
    webroot = None
    if conf:
        webroot = conf["webroot_map"].get(dom) or (conf["params"].get("webroot_path", "").rstrip(",").split(",")[0]
                                                   or None)
    fx = []
    v = views.get(dom) or (views[domains[0]] if domains and domains[0] in views else None)
    if cause == "http_404":
        if v and v.get("root") and not v.get("proxy") and auth == "webroot" and webroot and \
                webroot.rstrip("/") != v["root"].rstrip("/"):
            fx.append("Quickest fix: renew into the folder nginx really serves: `sudo certbot certonly --webroot -w %s "
                      "--cert-name %s -d %s` (this rewrites the renewal file, so later renewals use it too)." %
                      (v["root"], name, ",".join(cert.domains if cert and cert.domains else domains)))
        elif v and v.get("proxy"):
            fx.append("nginx passes /.well-known/acme-challenge/ to `%s`, so the application answers 404. Serve the "
                      "path from disk instead (below)." % v["proxy"])
        elif auth == "webroot":
            fx.append("certbot writes the file into the webroot%s, but the web server serves %s from another folder "
                      "or hands the path to the application. Point them at the same folder." %
                      (" `%s`" % webroot if webroot else "", dom))
        elif auth in ("nginx", "apache"):
            fx.append("The %s plugin adds a temporary rule to the server block whose `server_name` matches %s; a 404 "
                      "means another server block (or another machine) answered. Check `server_name` and duplicates "
                      "with `sudo %s`." % (auth, dom, "nginx -T" if auth == "nginx" else "apachectl -S"))
        elif auth == "standalone":
            fx.append("certbot's own server on port 80 never got the request: something else answers for %s (a proxy, "
                      "CDN or another machine)." % dom)
        fx.append("The robust fix is one folder for every challenge, served before any redirect or application: in the "
                  "port 80 server block add `location ^~ /.well-known/acme-challenge/ { root /var/www/letsencrypt; "
                  "default_type text/plain; }`, reload nginx, then `sudo certbot certonly --webroot -w "
                  "/var/www/letsencrypt --cert-name %s -d %s` (this also rewrites the renewal file)." %
                  (name, ",".join(cert.domains if cert and cert.domains else domains) or dom))
        fx.append("Test before asking Let's Encrypt: `echo ok | sudo tee %s/.well-known/acme-challenge/test && curl -i "
                  "http://%s/.well-known/acme-challenge/test` must print ok." % (webroot or "<webroot>", dom))
    elif cause == "http_403":
        if v and v.get("deny"):
            root = webroot or v.get("root") or "<webroot>"
            fx.append("In the port 80 server block for %s add `location ^~ /.well-known/acme-challenge/ { allow all; "
                      "root %s; default_type text/plain; }`; `^~` makes it win over `%s`. Then `sudo nginx -t && sudo "
                      "systemctl reload nginx`." % (dom, root, v.get("location") or "the deny rule"))
        else:
            fx.append("nginx: a `location ~ /\\.` rule with `deny all` also hides /.well-known/. Add `location ^~ "
                      "/.well-known/acme-challenge/ { allow all; root <webroot>; }` to the port 80 server block; `^~` "
                      "wins over regex locations.")
        fx.append("Apache: exclude the path from auth and deny rules: `<Location \"/.well-known/acme-challenge/\"> "
                  "Require all granted </Location>`.")
        fx.append("Firewalls and country blocks: Let's Encrypt validates from several places around the world at "
                  "once, so allow port 80 for everyone.")
        fx.append("Permissions: `namei -l <webroot>/.well-known/acme-challenge/test` must be readable by the web "
                  "server user.")
    elif cause == "rate_limit":
        fx = rate_fixes(doc, name)
    fx.append("Check without using up attempts: `sudo certbot renew --cert-name %s --dry-run` (uses the staging "
              "server)." % name if cause != "rate_limit" else
              "Test fixes against staging first: `sudo certbot renew --cert-name %s --dry-run`." % name)
    return fx


def rate_fixes(doc, name):
    fx = []
    text = " ".join(p["detail"] for p in doc.problems if p["cause"] == "rate_limit")
    m = RETRY_RE.search(text)
    when = m.group("t") if m else None
    if re.search(r"exact set", text):
        fx.append("Five certificates for exactly the same names were issued in the last 7 days. Use the certificate "
                  "you already have (`/etc/letsencrypt/live/%s/`) instead of requesting it again%s." %
                  (name, ", or wait until %s" % when if when else ""))
        fx.append("Reinstalling, Docker containers without a persistent `/etc/letsencrypt` volume and scripts that "
                  "run `certonly --force-renewal` cause this: keep /etc/letsencrypt between runs.")
    elif re.search(r"failed authorizations", text, re.I):
        fx.append("Five failed validations for this name in the last hour. Fix the validation problem first, test with "
                  "`--dry-run` (staging), then retry%s." % (" after %s" % when if when else " after an hour"))
    elif re.search(r"new orders", text, re.I):
        fx.append("Too many new orders from this account in 3 hours: something requests certificates in a loop. Stop "
                  "it, then retry%s." % (" after %s" % when if when else ""))
    elif re.search(r"registered domain|certificates per", text, re.I):
        fx.append("Too many certificates for the same registered domain this week: combine subdomains into fewer "
                  "certificates or use a wildcard%s." % (", and retry after %s" % when if when else ""))
    else:
        fx.append("Wait until the time given in the message%s, and test with `--dry-run` in the meantime." %
                  (" (%s)" % when if when else ""))
    return fx


def build(doc):
    findings = []
    certs = doc.certs

    # group ACME problems by cause and certificate
    groups = OrderedDict()
    for p in doc.problems:
        key = (p["cause"], p["cert"])
        groups.setdefault(key, []).append(p)

    def add(sev, cause, title, explain, evidence, fixes, domains=None, cert=None, prio=None):
        findings.append(OrderedDict([("severity", sev), ("cause", cause), ("title", title),
                                     ("certificate", cert), ("domains", domains or []), ("explanation", explain),
                                     ("evidence", evidence), ("fixes", fixes),
                                     ("priority", prio if prio is not None else CAUSES.get(cause, (9,))[0])]))

    views = {}
    for (cause, cname), ps in groups.items():
        prio, title, explain, fixes = CAUSES[cause]
        cert = certs.get(cname) if cname else None
        domains = []
        for p in ps:
            if p["domain"] and p["domain"] not in domains:
                domains.append(p["domain"])
        if cert is not None and not domains:
            domains = list(cert.domains)
        ev = []
        for p in ps[:6]:
            ev.append("%s: %s" % (p["domain"] or "(request)", p["detail"][:300]))
        facts = [p["facts"] for p in ps]
        if any(f.get("ipv6") for f in facts):
            v6 = sorted(set(f["ip"] for f in facts if f.get("ipv6")))
            ev.append("Let's Encrypt connected over IPv6 (%s): the AAAA record is used first, so it must point to this "
                      "server and the server must listen on `[::]:80`" % ", ".join(v6))
        if doc.expect_ips:
            versions = set(ipaddress.ip_address(x).version for x in doc.expect_ips)
            other = sorted(set(f["ip"] for f in facts if f.get("ip") and f["ip"] not in doc.expect_ips and
                               not f.get("cloudflare") and ipaddress.ip_address(f["ip"]).version in versions))
            if other:
                ev.append("Let's Encrypt connected to %s, not to this server (%s): the A/AAAA record points elsewhere" %
                          (", ".join(other), ", ".join(doc.expect_ips)))
        if cert is not None and cert.authenticator:
            ev.append("Certificate `%s` uses the %s authenticator%s" % (
                cert.name, cert.authenticator, " with installer %s" % cert.installer if cert.installer else ""))
        if doc.nginx is not None and cause in ("http_404", "http_403", "http_status", "wrong_content", "cdn_proxy",
                                               "conn_refused"):
            seen_v = {}
            for d in domains[:4]:
                v = doc.nginx.view(d.lstrip("*."))
                views[d] = v
                key = "; ".join(v["steps"])
                wr = None
                if cert is not None and cert.conf and v.get("root") and not v.get("proxy"):
                    wr = cert.conf["webroot_map"].get(d) or cert.conf["params"].get("webroot_path", "").rstrip(",")
                    if not (wr and wr.rstrip("/") != v["root"].rstrip("/") and cert.authenticator == "webroot"):
                        wr = None
                k2 = (key, wr)
                if k2 in seen_v:
                    seen_v[k2].append(d)
                    continue
                seen_v[k2] = [d]
            for (key, wr), ds in seen_v.items():
                ev.append("nginx for %s: %s" % (", ".join(ds), key))
                if wr:
                    ev.append("Mismatch: certbot writes the challenge files under `%s`, nginx serves %s from `%s`" %
                              (wr, ", ".join(ds), views[ds[0]]["root"]))
        if cause == "dns01_txt":
            hint = [h for h in doc.hints if "propagation-seconds" in h]
            if hint:
                m = re.search(r"currently (\d+) seconds", hint[0])
                if m:
                    ev.append("The plugin waited only %s seconds for the DNS change to spread" % m.group(1))
            if any(d.startswith("*.") for d in (cert.domains if cert else []) + doc.args_domains):
                ev.append("The request includes a wildcard and the base name: both need a TXT value at the same "
                          "`_acme-challenge` name")
        if cause == "rate_limit":
            m = RETRY_RE.search(" ".join(p["detail"] for p in ps))
            if m:
                ev.append("Let's Encrypt says: retry after %s" % m.group("t"))
        all_d = list(cert.domains) if cert is not None and cert.domains else domains
        prov = (cert.authenticator or "")[4:] if cert is not None and (cert.authenticator or "").startswith("dns-") \
            else "<provider>"
        fx = tailored_fixes(cause, cert, domains, doc, views) if not fixes else [
            f.replace("<name>", cert.name if cert else "<name>").replace("<domain>", domains[0].lstrip("*.") if domains
                                                                         else "<domain>").replace(
                "<domains>", ",".join(all_d) if all_d else "<domains>").replace("<provider>", prov) for f in fixes]
        proxied = [views[d]["proxy"] for d in domains if d in views and views[d].get("proxy")]
        if proxied and cause in ("cdn_proxy", "http_status", "wrong_content", "conn_refused"):
            fx.append("nginx hands this domain to `proxy_pass %s`, so even once the request arrives the application "
                      "answers the challenge. Add `location ^~ /.well-known/acme-challenge/ { root /var/www/letsencrypt; "
                      "default_type text/plain; }` to that server block and use `--webroot -w /var/www/letsencrypt`." %
                      proxied[0])
        if fixes and cause not in ("rate_limit",):
            fx.append("Check without using up attempts: `sudo certbot renew --cert-name %s --dry-run`." %
                      (cert.name if cert else "<name>"))
        sev = "error"
        t = title
        if cause == "rate_limit":
            m = re.search(r"too many ([a-z ]+?)(?: \(\d+\))? (?:already issued|for|from|in)", " ".join(
                p["detail"] for p in ps), re.I)
            if m:
                t = "Let's Encrypt rate limit: too many %s" % m.group(1).strip()
        add(sev, cause, t + (" (%s)" % fmt_domains(domains) if domains else ""), explain, ev, fx, domains,
            cname, prio)

    # local errors
    lgroups = OrderedDict()
    for x in doc.local:
        lgroups.setdefault((x["cause"], x["cert"]), []).append(x)
    for (cause, cname), xs in lgroups.items():
        prio, title, explain, fixes = CAUSES[cause]
        cert = certs.get(cname) if cname else None
        domains = list(cert.domains) if cert else []
        ev = []
        seen = set()
        for x in xs:
            line = x["line"]
            if cause == "nginx_test_failed" and "nginx: [emerg]" in line:
                line = line[line.find("nginx: [emerg]"):]
                line = re.split(r" \(SSL:|\\n|'\)", line)[0]
            line = re.sub(r"\s+", " ", line)[:300]
            if line not in seen:
                seen.add(line)
                ev.append(line)
        if cause == "nginx_test_failed":
            m = re.search(r"/etc/letsencrypt/live/([^/\s\"]+)/", " ".join(ev))
            if m:
                c2 = certs.get(m.group(1))
                if c2 is None and doc.have_list:
                    ev.append("`certbot certificates` has no certificate named `%s`: it was deleted or never issued" %
                              m.group(1))
                elif c2 is None:
                    ev.append("nginx points at certificate `%s`; if `sudo certbot certificates` does not list it, it was "
                              "deleted or never issued" % m.group(1))
                elif c2.valid is False:
                    ev.append("Certificate `%s` %s" % (m.group(1), "is expired" if (c2.days or 0) < 0 else
                                                       "is not valid"))
        if cert is not None and cert.conf is not None and cause == "port80_in_use":
            hooks = [k for k in ("pre_hook", "post_hook") if k in cert.conf["params"]]
            ev.append("Renewal file: authenticator %s, %s" % (cert.authenticator, "hooks: " + ", ".join(hooks) if hooks
                                                               else "no pre/post hooks"))
        name = cert.name if cert else "<name>"
        fx = [f.replace("{name}", name).replace("{domains}", ",".join(domains) or "<domains>") for f in fixes]
        add("error" if cause not in ("old_install", "hook_failed") else "warning", cause,
            title + (" (%s)" % name if cert else ""), explain, ev, fx, domains, cname, prio)

    # certificate state: attach urgency to the finding that explains a failed renewal
    def cause_of(c):
        return [f for f in findings if f["certificate"] == c.name and f["severity"] == "error"]

    for c in certs.values():
        if c.days is None or c.test_cert:
            continue
        own = cause_of(c)
        if c.days < 0:
            if own:
                for f in own:
                    f["evidence"].insert(0, "The certificate already expired on %s" % (c.expiry or "?"))
                    f["title"] += ", certificate already expired"
                    f["urgency"] = c.days
                continue
            add("error", "expired", "Certificate expired: %s" % c.name,
                "Browsers show a security warning for %s. No renewal attempt for it is in the input." %
                fmt_domains(c.domains),
                ["Expired on %s" % (c.expiry or "?")],
                ["If the site is still in use, run `sudo certbot renew --cert-name %s --dry-run` and feed the output "
                 "to this script." % c.name,
                 "If the site is gone, remove it from the web server config, then `sudo certbot delete --cert-name %s` "
                 "so renewal stops trying." % c.name], c.domains, c.name, 8)
            continue
        if c.days <= 10 or (c.days < 30 and c.status != "renewed"):
            left = "%d day%s" % (c.days, "" if c.days == 1 else "s")
            if own:
                for f in own:
                    f["evidence"].insert(0, "The certificate expires in %s (%s)" % (left, c.expiry or "?"))
                    f["title"] += ", expires in %s" % left
                    f["urgency"] = c.days
                continue
            add("error" if c.days <= 10 else "warning", "expiring", "Certificate expires in %s: %s" % (left, c.name),
                "certbot renews 30 days before expiry, so with %s left renewal has not been running or has been "
                "failing." % left,
                ["Expiry %s" % (c.expiry or "?")],
                ["Check the schedule: `systemctl list-timers | grep certbot` (snap) or `/etc/cron.d/certbot`, and run "
                 "`sudo certbot renew --cert-name %s --dry-run` to see the error." % c.name], c.domains, c.name,
                8 if c.days <= 10 else 9)
    for c in certs.values():
        staging = c.conf is not None and "staging" in c.conf["params"].get("server", "")
        if c.test_cert or staging:
            add("warning", "test_cert", "Staging (test) certificate in use: %s" % c.name,
                "This certificate comes from the Let's Encrypt staging server; browsers do not trust it.",
                (["`certbot certificates` says INVALID: TEST_CERT"] if c.test_cert else []) +
                (["Renewal file: server = %s" % c.conf["params"].get("server")] if staging else []),
                ["Get a real one: `sudo certbot certonly --cert-name %s --force-renewal --server "
                 "https://acme-v02.api.letsencrypt.org/directory%s` (or delete it and run your command without "
                 "`--staging`/`--test-cert`)." % (c.name, " --%s" % c.authenticator if c.authenticator in (
                     "nginx", "apache") else "")], c.domains, c.name, 9)

    # renewal configuration checks
    no_reload = []
    for c in certs.values():
        if c.conf is None:
            continue
        p = c.conf["params"]
        auth = p.get("authenticator")
        hooks = [k for k in ("deploy_hook", "renew_hook", "post_hook") if k in p]
        if auth == "standalone" and not any(f["cause"] == "port80_in_use" and f["certificate"] == c.name
                                            for f in findings):
            busy = doc.nginx is not None and any(80 in s["ports"] for s in doc.nginx.servers)
            if busy or "pre_hook" not in p:
                add("warning", "standalone_risk", "Standalone renewal needs port 80 free: %s" % c.name,
                    "Standalone mode starts its own server on port 80 at every renewal; it fails while nginx or "
                    "Apache listens there.",
                    ["Renewal file: authenticator = standalone, %s" % ("pre_hook = %s" % p["pre_hook"] if "pre_hook" in
                                                                        p else "no pre_hook")] +
                    (["nginx listens on port 80 on this server"] if busy else []),
                    ["Switch to `--nginx` or `--webroot` for this certificate (`sudo certbot certonly --nginx "
                     "--cert-name %s -d %s`), or add `pre_hook = systemctl stop nginx` and `post_hook = systemctl "
                     "start nginx` to the renewal file." % (c.name, ",".join(c.domains) or c.name)],
                    c.domains, c.name, 9)
        if auth in ("webroot", "standalone", "manual") or (auth and auth.startswith("dns")):
            if (not c.installer or c.installer == "None") and not hooks:
                no_reload.append(c)
        if auth == "manual":
            add("warning", "manual_noninteractive", "Manual certificate cannot renew automatically: %s" % c.name,
                CAUSES["manual_noninteractive"][2], ["Renewal file: authenticator = manual"],
                CAUSES["manual_noninteractive"][3], c.domains, c.name, 9)

    if no_reload:
        add("info", "no_reload", "No web server reload after renewal: %s" % ", ".join(c.name for c in no_reload),
            "These certificates renew without an installer plugin and without a hook, so certbot saves the new files "
            "but the web server keeps serving the old certificate from memory until it is reloaded or restarted. "
            "Ignore this if a deploy hook exists in /etc/letsencrypt/renewal-hooks/deploy/.",
            ["%s: authenticator %s, no installer, no deploy_hook/renew_hook/post_hook in the renewal file" %
             (c.name, c.authenticator) for c in no_reload],
            ["Add one deploy hook for all certificates: `printf '#!/bin/sh\\nsystemctl reload nginx\\n' | sudo tee "
             "/etc/letsencrypt/renewal-hooks/deploy/reload-nginx && sudo chmod +x "
             "/etc/letsencrypt/renewal-hooks/deploy/reload-nginx` (use your web server's reload command)."],
            [], None, 10)

    sev_rank = {"error": 0, "warning": 1, "info": 2}
    findings.sort(key=lambda f: (sev_rank[f["severity"]], f["priority"], f.get("urgency", 9999)))
    for f in findings:
        f.pop("priority", None)
        f.pop("urgency", None)

    rows = []
    for c in certs.values():
        causes = [f["title"].split(" (")[0] for f in findings if f["certificate"] == c.name and f["severity"] == "error"
                  and f["cause"] not in ("expired", "expiring")]
        rows.append(OrderedDict([("name", c.name), ("domains", c.domains), ("authenticator", c.authenticator),
                                 ("status", c.status or ("expired" if (c.days or 0) < 0 and c.days is not None
                                                         else "-")),
                                 ("expiry", c.expiry or c.not_due_until), ("days_left", c.days),
                                 ("test_cert", c.test_cert), ("problem", causes[0] if causes else None)]))
    failed = [c.name for c in certs.values() if c.status == "failed"]
    res = OrderedDict()
    res["files"] = doc.files
    res["certbot_version"] = doc.version
    res["install"] = doc.install
    res["dry_run"] = doc.dry_run
    res["period"] = [doc.first_ts, doc.last_ts] if doc.first_ts else None
    res["certificates"] = rows
    res["failed"] = failed
    res["verdict"] = make_verdict(findings, rows)
    res["findings"] = findings
    return res


def make_verdict(findings, rows):
    errs = [f for f in findings if f["severity"] == "error"]
    if not errs:
        warns = [f for f in findings if f["severity"] == "warning"]
        if warns:
            return "No failures, but: " + "; ".join(w["title"] for w in warns[:3]) + "."
        n = len(rows)
        return "No problems found%s." % (" in %d certificate%s" % (n, "" if n == 1 else "s") if n else "")
    first = errs[0]
    s = first["title"]
    if first["fixes"]:
        s += ". First fix: " + first["fixes"][0]
    others = [f["title"] for f in errs[1:4] if f["title"] != first["title"]]
    if others:
        s += " Also: " + "; ".join(others) + "."
    return s


def to_markdown(res):
    out = ["# Certbot failure report", "", "**Verdict:** " + res["verdict"], ""]
    files = ", ".join("%s (%s)" % (os.path.basename(f["file"]) if f["file"] != "-" else "stdin", f["type"])
                      for f in res["files"])
    info = "Read %s." % files
    if res["certbot_version"]:
        info += " certbot %s%s." % (res["certbot_version"], " (%s)" % res["install"] if res["install"] else "")
    if res["dry_run"]:
        info += " This was a dry run against the staging server."
    rows = res["certificates"]
    if rows:
        counts = OrderedDict()
        for r in rows:
            if r["status"] != "-":
                counts[r["status"]] = counts.get(r["status"], 0) + 1
        info += (" Certificates: %d" % len(rows) + (" (" if counts else "")) + ", ".join("%d %s" % (v, k.replace("_", " ")) for k, v in counts.items()) + (")." if counts else ".")
    out += [info, ""]
    if rows:
        out += ["## Certificates", "", "| Certificate | Domains | Authenticator | Status | Expires | Problem |",
                "|---|---|---|---|---|---|"]
        for r in rows:
            exp = r["expiry"] or "-"
            if r["days_left"] is not None:
                exp += " (expired)" if r["days_left"] < 0 else " (%d days)" % r["days_left"]
            if r["test_cert"]:
                exp += ", test cert"
            out.append("| %s | %s | %s | %s | %s | %s |" % (
                r["name"], fmt_domains(r["domains"], 3) or "-", r["authenticator"] or "-",
                r["status"].replace("_", " "), exp, r["problem"] or "-"))
        out.append("")
    if res["findings"]:
        out += ["## Findings", ""]
        for i, f in enumerate(res["findings"], 1):
            out.append("### %d. [%s] %s" % (i, f["severity"], f["title"]))
            out.append("")
            out.append(f["explanation"])
            out.append("")
            for e in f["evidence"]:
                out.append("- " + e.replace("`", "'") if e.count("`") % 2 else "- " + e)
            if f["fixes"]:
                out += ["", "Fix:", ""]
                for x in f["fixes"]:
                    out.append("- " + x)
            out.append("")
    return "\n".join(out).rstrip() + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain why certbot failed to get or renew a certificate.")
    ap.add_argument("files", nargs="+", help="certbot output, letsencrypt.log (.gz ok), `certbot certificates`, "
                                             "renewal/*.conf, `nginx -T`; - reads stdin")
    ap.add_argument("--expect-ip", action="append", default=[], help="this server's public IP; flags domains that "
                                                                     "point elsewhere (repeatable)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    try:
        Doctor.expect_ips = [str(ipaddress.ip_address(x)) for x in args.expect_ip]
    except ValueError as e:
        print("--expect-ip: %s" % e, file=sys.stderr)
        return 2
    try:
        res = analyse(args.files)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2) if args.json else to_markdown(res), end="" if not args.json else "\n")
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


Doctor.expect_ips = []

if __name__ == "__main__":
    sys.exit(main())
