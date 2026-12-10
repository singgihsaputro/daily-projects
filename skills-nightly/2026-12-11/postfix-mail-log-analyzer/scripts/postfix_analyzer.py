#!/usr/bin/env python3
"""Explain why mail sent through Postfix bounces, is deferred or sits in the queue.

Reads Postfix log lines (/var/log/mail.log, /var/log/maillog, journalctl -u postfix, docker logs; plain or .gz;
classic syslog or RFC 3339 timestamps) and optional `mailq` / `postqueue -p` output. Follows every message by
queue ID to its last status per recipient, groups failures by cause and destination, and flags server-side
problems: outbound port 25 blocked, missing PTR or IPv6 trouble, SPF/DKIM/DMARC rejections, block lists, rate
limits, a mailbox or web script sending spam, SASL password guessing, and configuration errors.

Usage:
  postfix_analyzer.py mail.log [mail.log.1.gz ...] [mailq.txt] [--domain toko.example] [--year 2026] [--json]
Exit codes: 0 nothing wrong, 1 delivery problems or server problems found, 2 input not recognised.
"""
import argparse
import datetime
import difflib
import gzip
import json
import os
import re
import sys
from collections import Counter, OrderedDict, defaultdict

SEV = {"error": 0, "warning": 1, "info": 2}
MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov",
                                       "Dec"], 1)}
SYSLOG_RX = re.compile(r"^(?:[\w.-]+\s+\|\s+)?(?:(?P<mon>[A-Z][a-z]{2})\s+(?P<day>\d{1,2})\s+(?P<hms>\d{2}:\d{2}:\d{2})|"
                       r"(?P<iso>\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\S*)\s+(?P<host>\S+)\s+"
                       r"(?P<prog>postfix[\w./-]*)/(?P<svc>[\w-]+)\[\d+\]:\s+(?P<msg>.*)$")
QID_RX = re.compile(r"^([0-9A-F]{6,12}|[0-9B-DF-HJ-NP-TV-Zb-df-hj-np-tv-z]{10,16}):\s+(.*)$")
DELIVERY_RX = re.compile(r"to=<([^>]*)>,(?: orig_to=<[^>]*>,)? relay=([^,]+), .*?(?:dsn=([\d.]+), )?"
                         r"status=(\w+)(?: \((.*)\))?$")
MAILQ_HEAD = re.compile(r"^([0-9A-F]{6,12}|[0-9B-DF-HJ-NP-TV-Zb-df-hj-np-tv-z]{10,16})([*!]?)\s+(\d+)\s+"
                        r"(\w{3} \w{3}\s+\d+ \d{2}:\d{2}:\d{2})\s+(\S*)$")
FREEMAIL = ["gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.id", "ymail.com", "rocketmail.com", "hotmail.com",
            "outlook.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com",
            "gmx.com", "mail.com", "zoho.com", "yandex.com"]
PROVIDER = [("google", "Gmail / Google Workspace"), ("gmail", "Gmail / Google Workspace"), ("outlook", "Microsoft (Outlook, Hotmail, 365)"),
            ("hotmail", "Microsoft (Outlook, Hotmail, 365)"), ("live.com", "Microsoft (Outlook, Hotmail, 365)"), ("yahoo", "Yahoo"),
            ("icloud", "iCloud")]

# id, severity, title, regex on the reason (with dsn prefixed), explanation, fixes
CAUSES = [
    ("port25_blocked", "error", "Outgoing port 25 is blocked or filtered",
     r"connect to \S+\[[\d.]+\]:25: (?:Connection timed out|No route to host)",
     "The server cannot open SMTP connections to other mail servers at all: connections to port 25 time out for "
     "every provider. Most cloud and VPS providers block outbound port 25 on new accounts.",
     ["Check from the server: nc -vz -w 5 gmail-smtp-in.l.google.com 25 (a timeout confirms the block).",
      "Ask the hosting provider to open outbound port 25 for this server, or send through a relay (smarthost) on "
      "port 587: relayhost = [smtp.your-relay.example]:587 with smtp_sasl_auth_enable = yes, "
      "smtp_sasl_password_maps = hash:/etc/postfix/sasl_passwd, smtp_tls_security_level = encrypt.",
      "After the change: postqueue -f to retry the deferred queue."]),
    ("ipv6_unreachable", "error", "IPv6 delivery attempts fail (no IPv6 route)",
     r"connect to \S+\[[0-9a-fA-F:]*:[0-9a-fA-F:]+\]:25: Network is unreachable",
     "Postfix tries the receivers' IPv6 addresses but the server has no working IPv6 route. Each attempt wastes "
     "time before IPv4 is tried.", ["If the server has no IPv6: inet_protocols = ipv4 in main.cf, then "
                                    "systemctl restart postfix.",
                                    "Or keep both and prefer IPv4: smtp_address_preference = ipv4."]),
    ("no_ptr", "error", "Rejected for a missing or mismatching reverse DNS (PTR) record",
     r"5\.7\.25|4\.7\.23|does not have a PTR record|PTR record|reverse DNS|reverse dns|rDNS|"
     r"cannot find your reverse hostname|Client host rejected: cannot find your hostname",
     "The receiver looked up the sending IP's reverse DNS (PTR) and found none, or a name that does not point back "
     "to the same IP. Gmail and Microsoft require it. IPv6 addresses often have no PTR even when IPv4 does.",
     ["Set the PTR of the server's IP to the mail host name (in the hosting provider's panel), and make sure that "
      "name has an A record pointing to the same IP; myhostname in main.cf should be that name.",
      "If only IPv6 is affected: set a PTR for the IPv6 address too, or send over IPv4 only "
      "(smtp_address_preference = ipv4 or inet_protocols = ipv4)."]),
    ("auth_dmarc", "error", "Rejected as unauthenticated: SPF, DKIM or DMARC fails",
     r"5\.7\.26|5\.7\.27|5\.7\.30|DMARC|dmarc|SPF|spf|DKIM|dkim|[Uu]nauthenticated|not authenticated|"
     r"sender (?:domain|address) .{0,40}authenticat|550 5\.7\.509|550 5\.7\.515",
     "The receiving provider could not verify that this server may send for the sender's domain: SPF does not list "
     "this IP, the mail is not DKIM-signed with the domain, and the domain's DMARC policy asks receivers to reject "
     "such mail. Gmail, Yahoo and Microsoft enforce this for all senders.",
     ["Add this server's IP to the domain's SPF record (for example v=spf1 ip4:<server-ip> include:... ~all).",
      "Sign outgoing mail with DKIM for the From domain (OpenDKIM or Rspamd as a milter) and publish the public key "
      "in DNS.",
      "Send with a From address in a domain whose SPF/DKIM you control: a web form that sends as the visitor's "
      "Gmail address will always fail DMARC; use your own address in From and the visitor in Reply-To."]),
    ("blocklisted", "error", "The sending IP is on a block list",
     r"block ?list|blacklist|S3150|Spamhaus|spamhaus|listed at|listed on|\bRBL\b|\bSBL\b|\bXBL\b|\bPBL\b|"
     r"Barracuda|bad reputation|poor reputation|banned sending IP|5\.7\.708|traffic not accepted from this IP",
     "The receiver refuses mail from this server's IP because it is on a reputation block list (its own or a public "
     "one such as Spamhaus). The usual cause is spam sent earlier from this IP: a compromised mailbox or web "
     "script, or a previous user of the IP.",
     ["Check which lists include the IP (the receiver's message often names it) and fix the cause first: see the "
      "compromised-sender findings in this report.",
      "Then request delisting: for Microsoft through its sender support form for the IP, for Spamhaus through its "
      "lookup page. Delisting before the cause is fixed only gets the IP listed again."]),
    ("spam_content", "warning", "Rejected as spam (content or reputation)",
     r"likely unsolicited|(?<!rate of )unsolicited mail|considered spam|detected as spam|\bspam\b|Spam|content rejected|"
     r"5\.7\.350|message rejected due to (?:content|reputation)|policy reasons",
     "The receiver scored the message itself (or the domain's recent mail) as spam.",
     ["Check the messages being sent: link-heavy bulk mail, URL shorteners, attachments from web forms.",
      "Make sure SPF, DKIM and DMARC pass; build reputation slowly for new domains or IPs."]),
    ("greylisted", "info", "Greylisted (normal first-time delay)",
     r"[Gg]reylist|grey-list|gray-list",
     "The receiver delays mail from senders it has not seen before. Postfix retries and it goes through.",
     ["Nothing to change."]),
    ("rate_limited", "warning", "Throttled by the receiver (too much mail too fast)",
     r"4\.7\.28|4\.7\.0 \[TS\w+\]|TSS0\d|unusual rate|too many|rate limit|rate-limit|throttl|"
     r"temporarily deferred due to unexpected volume|try again later|Try again later|4\.7\.1 .{0,40}later",
     "The receiving provider accepted some mail and asked the server to slow down. Postfix retries on its own; "
     "these become bounces only if the limit lasts longer than maximal_queue_lifetime (5 days by default).",
     ["Slow down per destination: in main.cf, smtp_destination_concurrency_limit = 2 and "
      "smtp_destination_rate_delay = 1s (or a separate transport for the busy provider).",
      "For newsletters, send in batches and remove addresses that bounce."]),
    ("user_unknown", "warning", "Recipient address does not exist",
     r"5\.1\.1|5\.1\.10|5\.4\.1 .{0,40}Access denied|[Uu]ser unknown|[Nn]o such user|(?<![Dd]omain )does not exist|"
     r"[Uu]nknown user|[Uu]nrouteable address|[Rr]ecipient (?:address )?rejected|[Ii]nvalid recipient|"
     r"[Aa]ddress rejected|mailbox unavailable|account (?:has been )?disabled|[Mm]ailbox not found",
     "The receiving server says the mailbox does not exist (typo, closed account, or an old list).",
     ["Remove or correct these addresses in the application or mailing list; repeated sends to unknown users hurt "
      "the domain's reputation."]),
    ("mailbox_full", "info", "Recipient mailbox full",
     r"5\.2\.2|4\.2\.2|[Oo]ver ?quota|[Qq]uota exceeded|[Mm]ailbox (?:is )?full|insufficient (?:system )?storage",
     "The recipient's mailbox is over its quota; nothing to fix on this server.",
     ["Tell the recipient through another channel, or retry later."]),
    ("too_big", "warning", "Message too large for the receiver",
     r"5\.3\.4|5\.2\.3|[Mm]essage (?:size )?(?:exceeds|too (?:big|large))|size limit",
     "The message (usually attachments) is bigger than the receiving server accepts.",
     ["Send large files as download links; Gmail accepts about 25 MB including encoding overhead."]),
    ("dns_failure", "error", "DNS lookups fail on this server",
     r"Host not found, try again|Name service error .{0,80}try again|[Tt]emporary failure in name resolution|"
     r"DNS (?:lookup|query) (?:failure|error)",
     "Postfix could not resolve receivers' MX records: the server's own DNS resolution is failing. When Postfix runs "
     "chrooted, it reads /var/spool/postfix/etc/resolv.conf, which can be stale after the host's resolver changed.",
     ["Test: dig +short mx gmail.com and dig @127.0.0.53 +short mx gmail.com.",
      "Copy the current resolver into the chroot: cp /etc/resolv.conf /var/spool/postfix/etc/resolv.conf && "
      "systemctl restart postfix (Debian and Ubuntu do this on restart)."]),
    ("domain_not_found", "warning", "Recipient domain does not exist",
     r"Host or domain name not found|Name service error for name=\S+ type=(?:MX|A|AAAA): Host not found(?!, try again)|"
     r"[Dd]omain (?:not found|does not exist)|NXDOMAIN",
     "There is no mail server for the recipient's domain: usually a typo in the address.",
     ["Correct the addresses (see the suggestions); validate addresses where users type them."]),
    ("tls", "warning", "TLS problem with the receiving server",
     r"TLS is required, but|Cannot start TLS|TLS handshake|certificate verification failed|"
     r"[Ss]erver certificate not (?:verified|trusted)|SSL_connect error",
     "Either this server requires TLS (smtp_tls_security_level = encrypt or verify) and the receiver does not offer "
     "it or presents a certificate that fails verification, or the TLS handshake fails.",
     ["For normal Internet mail use smtp_tls_security_level = may (opportunistic TLS); keep encrypt/verify only "
      "for relays you control."]),
    ("loops_back", "error", "Mail for a domain loops back to this server",
     r"loops back to myself",
     "The MX of the recipient's domain points to this server, but Postfix is not configured to accept that domain "
     "locally.", ["Add the domain to mydestination, virtual_mailbox_domains or virtual_alias_domains, or fix the "
                  "MX record if mail for it should go elsewhere."]),
    ("relay_auth", "error", "The relay (smarthost) refuses this server",
     r"SASL authentication failed|Relay access denied|[Aa]uthentication (?:required|failed)|5\.7\.0 .{0,40}"
     r"[Aa]uthentication|530 5\.7\.\d|535 5\.7\.\d|Must issue a STARTTLS",
     "Mail goes through a relay (relayhost) that requires login, and the login is missing or wrong.",
     ["Check /etc/postfix/sasl_passwd ([smtp.relay.example]:587 user:password), run postmap "
      "/etc/postfix/sasl_passwd, and set smtp_sasl_auth_enable = yes, smtp_sasl_security_options = noanonymous, "
      "smtp_tls_security_level = encrypt.", "Then postqueue -f."]),
    ("refused", "warning", "The receiving server refuses connections",
     r"connect to \S+:25: Connection refused|lost connection with \S+ while|conversation with \S+ timed out",
     "The receiver's mail server is down or dropping connections. If only one domain is affected, the problem is on "
     "their side; Postfix keeps retrying.", ["Nothing to change here unless the domain is yours."]),
    ("local_unknown", "warning", "Local recipient unknown on this server",
     r"unknown user: |User unknown in (?:local recipient|virtual mailbox|virtual alias) table",
     "A message for a local or virtual address found no mailbox on this server.",
     ["Create the mailbox or an alias (/etc/aliases then newaliases, or virtual_alias_maps then postmap)."]),
]
COMPILED = [(c[0], re.compile(c[3])) for c in CAUSES]
CAUSE = {c[0]: c for c in CAUSES}

SERVER_RULES = [
    ("auth_socket", "error", "Postfix cannot reach the SASL authentication service",
     r"SASL: Connect to \S+ failed|warning: SASL authentication failure: cannot connect to saslauthd|"
     r"xsasl_dovecot_server_connect: Connect to \S+ failed",
     "Mail clients cannot log in to send mail because the Dovecot (or saslauthd) auth socket is missing.",
     ["Check that Dovecot is running and that its auth service listens on the socket Postfix expects "
      "(smtpd_sasl_path = private/auth means /var/spool/postfix/private/auth)."]),
    ("map_outdated", "warning", "A lookup table was edited but not rebuilt",
     r"database (\S+) is older than source file",
     "Postfix uses the old .db file, so recent changes (aliases, transport, sasl_passwd) are ignored.",
     ["Run postmap on the file named in the warning (newaliases for /etc/aliases), then postfix reload."]),
    ("rbl_query_blocked", "error", "Spamhaus DNS lookups are refused (public resolver)",
     r"blocked using \S*spamhaus\S*; Error: open resolver|returnc/pub|spamhaus\S* .{0,40}127\.255\.255\.25[0-9]",
     "Spamhaus refuses queries that come through public DNS resolvers (such as 8.8.8.8) and answers them with an "
     "error code. Postfix treats that answer as a listing, so legitimate senders are rejected.",
     ["Use a local caching resolver (unbound) for the server, or register for Spamhaus's free data query service "
      "and use its query key in the RBL name."]),
    ("fatal", "error", "Postfix fatal errors",
     r"^(?:fatal|panic): ",
     "A Postfix process stopped on a configuration or system error.",
     ["Read the message, fix main.cf or master.cf, then run postfix check and systemctl restart postfix."]),
    ("ipv6_unreachable", "error", "IPv6 delivery attempts fail (no IPv6 route)",
     r"connect to \S+\[[0-9a-fA-F]*:[0-9a-fA-F:]+\]:25: Network is unreachable",
     CAUSES[1][4], CAUSES[1][5]),
    ("hostname_mismatch", "info", "Clients whose host name does not resolve back to their IP",
     r"warning: hostname \S+ does not resolve to address",
     "Connecting clients have reverse DNS that does not resolve back to their IP. Mostly harmless for inbound "
     "mail.", ["Nothing to change unless legitimate senders are rejected because of it."]),
]
SERVER_COMPILED = [(r[0], re.compile(r[3])) for r in SERVER_RULES]


class InputError(Exception):
    pass


def read_lines(path):
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (IOError, OSError) as e:
        raise InputError("Cannot read %s: %s" % (path, e))
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = gzip.decompress(raw)
        except (OSError, EOFError) as e:
            raise InputError("%s looks gzipped but cannot be decompressed: %s" % (path, e))
    return raw.decode("utf-8", "replace").splitlines()


def parse_time(m, year):
    if m.group("iso"):
        return datetime.datetime.strptime(m.group("iso"), "%Y-%m-%dT%H:%M:%S")
    h, mi, s = [int(x) for x in m.group("hms").split(":")]
    return datetime.datetime(year, MONTHS.get(m.group("mon"), 1), int(m.group("day")), h, mi, s)


def domain_of(addr):
    return addr.rsplit("@", 1)[1].lower() if "@" in addr else ""


def provider_of(domain, relay):
    s = (domain + " " + relay).lower()
    for key, name in PROVIDER:
        if key in s:
            return name
    return None


# Gmail 4.7.28 and Yahoo TSS04 mention spam but are rate limits on the IP.
RATE_FIRST = re.compile(r"4\.7\.28|\[TSS0\d\]")


def classify(reason, dsn):
    text = "%s %s" % (dsn or "", reason or "")
    if RATE_FIRST.search(text):
        return "rate_limited"
    for cid, rx in COMPILED:
        if rx.search(text):
            return cid
    if dsn and dsn.startswith("5"):
        return "other_5xx"
    return "other_4xx" if dsn and dsn.startswith("4") else "other"


def shorten(reason):
    r = re.sub(r"\s+", " ", reason or "").strip()
    r = re.sub(r"(?:\d{3}[- ]\d\.\d\.\d+ ){2,}", "", r)
    return r[:260]


def parse_mailq(lines):
    """postqueue -p / mailq output -> list of entries."""
    out, cur = [], None
    for line in lines:
        m = MAILQ_HEAD.match(line.strip())
        if m:
            cur = {"qid": m.group(1), "state": {"*": "active", "!": "hold"}.get(m.group(2), "deferred"),
                   "size": int(m.group(3)), "arrival": m.group(4), "sender": m.group(5), "reason": "",
                   "recipients": []}
            out.append(cur)
            continue
        if cur is None:
            continue
        s = line.strip()
        if s.startswith("(") and s.endswith(")"):
            cur["reason"] = s[1:-1]
        elif "@" in s and " " not in s:
            cur["recipients"].append(s)
        elif not s:
            cur = None
    return out


# ------------------------------------------------------------------ analysis

def analyse(entries, mailq, own_domains, top):
    msgs = OrderedDict()
    noqueue = Counter()
    noqueue_examples = {}
    sasl_fail = Counter()
    sasl_ok_ips = defaultdict(set)
    server = defaultdict(lambda: {"count": 0, "example": "", "detail": Counter()})
    times = []
    for t, svc, msg, line in entries:
        times.append(t)
        server_hit = False
        for rid, rx in SERVER_COMPILED:
            sm = rx.search(msg)
            if sm:
                server_hit = True
                server[rid]["count"] += 1
                server[rid]["example"] = server[rid]["example"] or line
                if sm.groups():
                    server[rid]["detail"][sm.group(1)] += 1
        m = re.search(r"warning: [\w.-]*\[([\d.a-fA-F:]+)\]: SASL \w+ authentication failed", msg)
        if m:
            sasl_fail[m.group(1)] += 1
            continue
        if msg.startswith("NOQUEUE: reject:"):
            if server_hit:
                continue
            rm = re.search(r"RCPT from \S+?\[[^\]]+\]: (\d{3} [\d.]+ .*?);", msg)
            key = rm.group(1) if rm else msg[:120]
            key = re.sub(r"<[^>]*>", "<...>", key)
            key = re.sub(r"\[[\d.a-fA-F:]+\]", "[ip]", key)
            noqueue[key] += 1
            noqueue_examples.setdefault(key, line)
            continue
        qm = QID_RX.match(msg)
        if not qm:
            continue
        qid, rest = qm.group(1), qm.group(2)
        mm = msgs.get(qid)
        if mm is None:
            mm = msgs[qid] = {"qid": qid, "from": None, "client": None, "sasl": None, "uid": None, "first": t,
                              "rcpts": OrderedDict(), "size": 0, "expired": False}
        if svc == "smtpd" and rest.startswith("client="):
            cm = re.match(r"client=([^,\s]+)(?:, sasl_method=\w+, sasl_username=(\S+))?", rest)
            if cm:
                mm["client"] = cm.group(1)
                if cm.group(2):
                    mm["sasl"] = cm.group(2)
                    ip = re.search(r"\[([^\]]+)\]", cm.group(1))
                    if ip:
                        sasl_ok_ips[cm.group(2)].add(ip.group(1))
        elif svc == "pickup":
            um = re.search(r"uid=(\d+) from=<([^>]*)>", rest)
            if um:
                mm["uid"] = um.group(1)
                mm["from"] = mm["from"] or um.group(2)
        elif svc == "qmgr" and rest.startswith("from=<"):
            fm = re.match(r"from=<([^>]*)>, (?:size=(\d+)|status=expired)", rest)
            if fm:
                mm["from"] = fm.group(1)
                if fm.group(2):
                    mm["size"] = int(fm.group(2))
                else:
                    mm["expired"] = True
        else:
            dm = DELIVERY_RX.search(rest)
            if dm:
                rcpt, relay, dsn, status, reason = dm.groups()
                r = mm["rcpts"].setdefault(rcpt.lower(), {"status": None, "attempts": 0, "relay": relay, "dsn": None,
                                                           "reason": "", "cause": None, "last": t, "line": line,
                                                           "was_deferred": False})
                r["attempts"] += 1
                r["status"], r["relay"], r["last"], r["line"] = status, relay, t, line
                if status != "sent":
                    r["dsn"], r["reason"] = dsn, reason or ""
                    r["cause"] = classify(reason, dsn)
                    if status == "deferred":
                        r["was_deferred"] = True
                        r["deferred_cause"] = r["cause"]
    if not own_domains:
        senders = Counter(domain_of(m["from"] or "") for m in msgs.values()
                          if (m["sasl"] or m["uid"] or (m["client"] or "").startswith(("localhost", "127.0.0.1")))
                          and m["from"])
        own_domains = set(d for d, _ in senders.most_common(3) if d and d not in FREEMAIL)
    own_domains = set(d.lower() for d in own_domains)

    status = Counter()
    groups = defaultdict(lambda: {"recipients": 0, "messages": set(), "domains": Counter(), "providers": Counter(),
                                  "dsn": Counter(), "reasons": Counter(), "example": "", "first": None, "last": None,
                                  "final": Counter(), "addresses": Counter(), "senders": Counter()})
    delayed_then_sent = Counter()
    outbound = 0
    for mm in msgs.values():
        for rcpt, r in mm["rcpts"].items():
            dom = domain_of(rcpt)
            if dom not in own_domains:
                outbound += 1
            status[r["status"]] += 1
            if r["status"] == "sent":
                if r["was_deferred"]:
                    delayed_then_sent[r.get("deferred_cause")] += 1
                continue
            g = groups[r["cause"]]
            g["recipients"] += 1
            g["messages"].add(mm["qid"])
            g["domains"][dom] += 1
            g["addresses"][rcpt] += 1
            g["senders"][(mm["from"] or "").lower()] += 1
            prov = provider_of(dom, r["relay"])
            if prov:
                g["providers"][prov] += 1
            if r["dsn"]:
                g["dsn"][r["dsn"]] += 1
            g["reasons"][shorten(r["reason"])] += 1
            g["final"][r["status"]] += 1
            g["example"] = g["example"] or r["line"]
            g["first"] = r["last"] if g["first"] is None or r["last"] < g["first"] else g["first"]
            g["last"] = r["last"] if g["last"] is None or r["last"] > g["last"] else g["last"]

    findings = []
    for cid, g in groups.items():
        c = CAUSE.get(cid)
        if c:
            sev, title, expl, fix = c[1], c[2], c[4], list(c[5])
        else:
            sev = "warning"
            title = {"other_5xx": "Other permanent rejections (5xx)",
                     "other_4xx": "Other temporary failures (4xx)"}.get(cid, "Other delivery failures")
            expl, fix = "Read the receivers' messages below.", ["Search the exact text of the reply."]
        if cid == "port25_blocked" and len(g["domains"]) < 2:
            sev, title = "warning", "Connections to one receiver's port 25 time out"
            expl = ("Only one destination is affected, so this is more likely the receiver's side than a block on "
                    "this server.")
            fix = ["Wait and retry; if more domains show the same, check outbound port 25."]
        f = {"kind": cid, "severity": sev, "title": title, "recipients": g["recipients"],
             "messages": len(g["messages"]), "final": dict(g["final"]),
             "domains": g["domains"].most_common(top), "providers": g["providers"].most_common(3),
             "dsn": g["dsn"].most_common(3), "reasons": g["reasons"].most_common(3), "why": expl, "fix": fix,
             "example": g["example"][:500], "first": fmt(g["first"]), "last": fmt(g["last"])}
        if cid == "domain_not_found":
            sugg = []
            for d, _ in g["domains"].most_common(20):
                close = difflib.get_close_matches(d, FREEMAIL, n=1, cutoff=0.75)
                if close and close[0] != d:
                    sugg.append("%s -> %s" % (d, close[0]))
            f["suggestions"] = sugg
            if sugg:
                f["why"] += " Likely typos: %s." % ", ".join(sugg)
        if cid == "user_unknown":
            f["addresses"] = [a for a, _ in g["addresses"].most_common(top)]
        if cid == "auth_dmarc":
            foreign = Counter()
            for snd, n in g["senders"].items():
                d = domain_of(snd)
                if d and d not in own_domains:
                    foreign[d] += n
            f["foreign_sender_domains"] = foreign.most_common(top)
            if foreign:
                f["why"] += (" %d of these messages use a From address in a domain this server does not send for "
                             "(%s), so they can never pass DMARC from here." % (
                                 sum(foreign.values()), ", ".join(d for d, _ in foreign.most_common(3))))
        findings.append(f)

    # who sends: compromised account / script
    per_sender = defaultdict(lambda: {"messages": 0, "rcpts": 0, "failed": 0, "domains": set(), "ips": set(),
                                      "first": None, "last": None})
    for mm in msgs.values():
        if mm["sasl"]:
            key = "SASL login %s" % mm["sasl"]
        elif mm["uid"]:
            key = "local program uid=%s (sender %s)" % (mm["uid"], mm["from"] or "?")
        else:
            continue
        s = per_sender[key]
        s["messages"] += 1
        s["rcpts"] += len(mm["rcpts"])
        s["failed"] += sum(1 for r in mm["rcpts"].values() if r["status"] != "sent")
        s["domains"].update(domain_of(r) for r in mm["rcpts"])
        if mm["sasl"]:
            s["ips"] |= sasl_ok_ips.get(mm["sasl"], set())
        s["first"] = mm["first"] if s["first"] is None or mm["first"] < s["first"] else s["first"]
        s["last"] = mm["first"] if s["last"] is None or mm["first"] > s["last"] else s["last"]
    total_auth = sum(s["rcpts"] for s in per_sender.values()) or 1
    for key, s in sorted(per_sender.items(), key=lambda kv: -kv[1]["rcpts"]):
        hours = max(1.0, ((s["last"] - s["first"]).total_seconds() / 3600.0) if s["first"] else 1.0)
        rate = s["rcpts"] / hours
        fail = s["failed"] / float(s["rcpts"] or 1)
        many_ips = len(s["ips"]) >= 5
        if s["rcpts"] >= 100 and (fail >= 0.3 or many_ips) and len(s["domains"]) >= 20:
            reasons = ["%d recipients at %d domains (%.0f%% of authenticated or local mail)" % (
                s["rcpts"], len(s["domains"]), 100.0 * s["rcpts"] / total_auth),
                "%.0f%% not delivered" % (100 * fail), "about %.0f recipients an hour" % rate]
            if many_ips:
                reasons.append("logged in from %d different IPs" % len(s["ips"]))
            findings.append({
                "kind": "compromised_sender", "severity": "error",
                "title": "%s looks like it is sending spam" % key,
                "recipients": s["rcpts"], "messages": s["messages"], "final": {}, "domains": [], "providers": [],
                "dsn": [], "reasons": [], "first": fmt(s["first"]), "last": fmt(s["last"]),
                "why": "This sender stands out: %s. That is the pattern of a stolen mailbox password or an abused web "
                       "form or script, and it is what gets the server's IP block-listed." % "; ".join(reasons),
                "fix": (["Change the mailbox password now, then remove its queued mail: postqueue -p | "
                         "grep -B2 <address>, and postsuper -d <queue id> (or postsuper -d ALL deferred after "
                         "checking).",
                         "Limit damage next time: smtpd_client_message_rate_limit and a per-user rate limit (for "
                         "example with policyd-rate-limit or Rspamd), and fail2ban on SASL failures."]
                        if key.startswith("SASL") else
                        ["Find the script: the uid is the web server user; look for recently changed PHP files and "
                         "for form handlers without captcha or rate limits; check the web access log at the times "
                         "above.", "Delete the spam from the queue (postsuper -d <queue id>) once the script is "
                                   "stopped."]),
                "example": ""})
    brute = [(ip, n) for ip, n in sasl_fail.most_common() if n >= 10]
    if brute:
        total = sum(sasl_fail.values())
        succeeded = ["%s (as %s)" % (ip, ", ".join(sorted(u for u, ips in sasl_ok_ips.items() if ip in ips)))
                     for ip, _ in brute if any(ip in ips for ips in sasl_ok_ips.values())]
        findings.append({
            "kind": "sasl_bruteforce", "severity": "error" if succeeded else "warning",
            "title": "Password guessing on SMTP login (%d failures from %d IP%s)" % (
                total, len(sasl_fail), "" if len(sasl_fail) == 1 else "s"),
            "recipients": 0, "messages": 0, "final": {}, "domains": [], "providers": [], "dsn": [], "reasons": [],
            "first": "-", "last": "-",
            "why": "Top sources: %s.%s" % (", ".join("%s (%d)" % x for x in brute[:5]),
                                           " %s later logged in successfully: treat that account as compromised." %
                                           ", ".join(succeeded) if succeeded else ""),
            "fix": ["Block repeat offenders with fail2ban (postfix-sasl jail) and require strong passwords.",
                    "Offer SMTP login only on port 587/465 with TLS, not on port 25 (smtpd_sasl_auth_enable = no in "
                    "main.cf, enabled only for submission in master.cf)."],
            "example": ""})
    for rid, s in server.items():
        if any(f["kind"] == rid for f in findings):
            continue
        r = [x for x in SERVER_RULES if x[0] == rid][0]
        why = r[4]
        if s["detail"]:
            why += " Files: %s." % ", ".join(d for d, _ in s["detail"].most_common(5))
        findings.append({"kind": rid, "severity": r[1], "title": r[2], "recipients": 0, "messages": s["count"],
                         "final": {}, "domains": [], "providers": [], "dsn": [], "reasons": [], "first": "-",
                         "last": "-", "why": why, "fix": r[5], "example": s["example"][:500]})
    if noqueue:
        relay = sum(n for k, n in noqueue.items() if "Relay access denied" in k)
        findings.append({"kind": "inbound_rejects", "severity": "info",
                         "title": "Inbound connections rejected by this server (%d)" % sum(noqueue.values()),
                         "recipients": 0, "messages": 0, "final": {}, "domains": [], "providers": [], "dsn": [],
                         "reasons": noqueue.most_common(5), "first": "-", "last": "-",
                         "why": "These are other servers or bots that this server refused (block list hits, unknown "
                                "users, relay attempts%s). That is the server protecting itself." % (
                                    ": %d relay attempts were refused, so it is not an open relay" % relay
                                    if relay else ""),
                         "fix": ["Nothing to change unless a legitimate sender is among them."],
                         "example": noqueue_examples[noqueue.most_common(1)[0][0]][:500]})
    q = None
    if mailq:
        qr = Counter(classify(e["reason"], None) for e in mailq)
        qs = Counter(e["sender"] for e in mailq)
        q = {"messages": len(mailq), "recipients": sum(len(e["recipients"]) for e in mailq),
             "size": sum(e["size"] for e in mailq), "causes": qr.most_common(), "senders": qs.most_common(5),
             "held": sum(1 for e in mailq if e["state"] == "hold")}
    findings.sort(key=lambda f: (SEV[f["severity"]], -f["recipients"], -f["messages"]))
    summary = {"lines": len(entries), "span": "%s to %s" % (fmt(min(times)), fmt(max(times))) if times else "-",
               "messages": len(msgs), "recipients": sum(status.values()), "status": dict(status),
               "outbound_recipients": outbound, "own_domains": sorted(own_domains),
               "delayed_then_delivered": sum(delayed_then_sent.values())}
    res = {"summary": summary, "findings": findings, "queue": q}
    res["verdict"] = verdict(res)
    return res


NAMES = ("Postfix", "Spamhaus", "Gmail", "Microsoft", "Yahoo", "Dovecot", "SASL", "IPv6", "TLS", "DNS")


def lower_first(s):
    w = s.split(" ", 1)[0]
    keep = w in NAMES or (len(w) > 1 and w.isupper()) or any(c.isupper() for c in w[1:]) or "@" in s[:40]
    return s if keep else s[0].lower() + s[1:]


def fmt(t):
    return t.strftime("%Y-%m-%d %H:%M:%S") if t else "-"


def verdict(res):
    s = res["summary"]
    errs = [f for f in res["findings"] if f["severity"] == "error"]
    warns = [f for f in res["findings"] if f["severity"] == "warning"]
    failed = s["recipients"] - s["status"].get("sent", 0)
    head = ""
    if s["recipients"]:
        head = "%d of %d recipients not delivered. " % (failed, s["recipients"]) if failed else \
            "All %d recipients delivered. " % s["recipients"]
    if errs:
        f = errs[0]
        extra = ""
        if f["recipients"]:
            extra = " (%d recipient%s%s)" % (f["recipients"], "" if f["recipients"] == 1 else "s", ", mostly " + ", ".join(d for d, _ in f["domains"][:3])
                                            if f["domains"] else "")
        others = errs[1:3] + warns[:1]
        tail = "; also: " + "; ".join(lower_first(x["title"]) for x in others) if others else ""
        return head + "Main problem: %s%s%s." % (lower_first(f["title"]), extra, tail)
    if warns:
        return head + "No server-side fault found; %s (%d)." % (warns[0]["title"], warns[0]["recipients"] or
                                                               warns[0]["messages"])
    if res["queue"] and res["queue"]["messages"]:
        return head + "%d messages are waiting in the queue." % res["queue"]["messages"]
    return head + "Nothing wrong found."


def to_markdown(res, top):
    s = res["summary"]
    out = ["# Postfix mail log report", "", "**Verdict:** %s" % res["verdict"], ""]
    if s["lines"]:
        st = ", ".join("%s %d" % kv for kv in sorted(s["status"].items(), key=lambda kv: -kv[1]))
        out.append("%d Postfix log lines, %s. %d messages, %d recipients (%s)%s. Own domains: %s." % (
            s["lines"], s["span"], s["messages"], s["recipients"], st or "none delivered yet",
            "; %d delivered after delays" % s["delayed_then_delivered"] if s["delayed_then_delivered"] else "",
            ", ".join(s["own_domains"]) or "not detected (pass --domain)"))
        out.append("")
    if res["queue"]:
        q = res["queue"]
        out += ["Queue: %d messages, %d recipients, %.1f KB%s. Reasons: %s. Top senders: %s." % (
            q["messages"], q["recipients"], q["size"] / 1024.0, ", %d on hold" % q["held"] if q["held"] else "",
            ", ".join("%s %d" % (CAUSE[k][2] if k in CAUSE else k, n) for k, n in q["causes"]),
            ", ".join("%s (%d)" % kv for kv in q["senders"])), ""]
    if res["findings"]:
        out += ["| # | Severity | Problem | Recipients | Destinations | When |", "|---|---|---|---:|---|---|"]
        for i, f in enumerate(res["findings"], 1):
            dest = ", ".join("%s (%d)" % kv for kv in f["domains"][:3]) or "-"
            when = "-" if f["first"] == "-" else ("%s to %s" % (f["first"], f["last"][11:]) if f["first"][:10] ==
                                                  f["last"][:10] else "%s to %s" % (f["first"], f["last"]))
            out.append("| %d | %s | %s | %s | %s | %s |" % (i, f["severity"], f["title"], f["recipients"] or "-",
                                                            dest, when))
        out.append("")
        for i, f in enumerate(res["findings"], 1):
            out += ["## %d. %s" % (i, f["title"]), ""]
            meta = []
            if f["recipients"]:
                meta.append("%d recipient%s in %d message%s%s" % (
                    f["recipients"], "" if f["recipients"] == 1 else "s", f["messages"],
                    "" if f["messages"] == 1 else "s",
                    " (%s)" % ", ".join("%s %d" % kv for kv in f["final"].items()) if f["final"] else ""))
            if f["providers"]:
                meta.append("providers: " + ", ".join("%s (%d)" % kv for kv in f["providers"]))
            if f["dsn"]:
                meta.append("DSN " + ", ".join("%s (%d)" % kv for kv in f["dsn"]))
            if meta:
                out += ["; ".join(meta) + ".", ""]
            out += [f["why"], ""]
            if f.get("addresses"):
                out += ["Addresses: " + ", ".join(f["addresses"][:top]), ""]
            if f["reasons"]:
                out += ["Replies:", ""] + ["- %s (%d)" % kv for kv in f["reasons"][:3]] + [""]
            out += ["**Fix:**", ""] + ["%d. %s" % (j, x) for j, x in enumerate(f["fix"], 1)] + [""]
            if f["example"]:
                out += ["```", f["example"], "```", ""]
    return "\n".join(out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain Postfix bounces, deferrals and queue build-up.")
    ap.add_argument("files", nargs="+", help="mail.log files (plain or .gz) and optional mailq output")
    ap.add_argument("--domain", action="append", default=[], help="your own mail domain(s); detected if omitted")
    ap.add_argument("--year", type=int, help="year for syslog timestamps without one (default: this year)")
    ap.add_argument("--top", type=int, default=5, help="destinations and addresses to list per finding")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    year = args.year or datetime.date.today().year
    entries, mailq, unknown = [], [], []
    try:
        for path in args.files:
            lines = read_lines(path)
            got = 0
            for line in lines:
                m = SYSLOG_RX.match(line.strip())
                if m:
                    entries.append((parse_time(m, year), m.group("svc"), m.group("msg"), line.strip()))
                    got += 1
            if not got:
                q = parse_mailq(lines)
                if q or any("Mail queue is empty" in l for l in lines[:5]):
                    mailq += q
                    continue
                unknown.append(os.path.basename(path))
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    if unknown:
        print("Not recognised as a Postfix log or mailq output: %s. Expected lines like "
              "'Dec 10 08:15:03 mail postfix/smtp[1250]: 4F2A11C0A3B: to=<...>, relay=..., status=sent'. "
              "Get them with: grep postfix /var/log/mail.log or journalctl -u postfix." % ", ".join(unknown),
              file=sys.stderr)
        if not entries and not mailq:
            return 2
        print("Continuing with the other files.", file=sys.stderr)
    if not entries and not mailq:
        print("No Postfix log lines found.", file=sys.stderr)
        return 2
    entries.sort(key=lambda e: e[0])
    res = analyse(entries, mailq, set(args.domain), args.top)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
    else:
        print(to_markdown(res, args.top))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
