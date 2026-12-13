#!/usr/bin/env python3
"""Find why an SSH connection or login fails, from output you already have.

Reads any mix of these, in any order (the type is worked out from the content):
  - client output: ssh -v / -vvv, scp, sftp, rsync or git error output
  - server log lines: /var/log/auth.log, /var/log/secure, journalctl -u ssh, or sshd -d output
  - sshd_config or `sshd -T` output, and the client's ~/.ssh/config
  - authorized_keys, .pub files, `ssh-add -l` or `ssh-keygen -lf` output
  - `namei -l`, `ls -la` or `stat -c '%a %U %G %n'` listings of the home directory, ~/.ssh and the key files
and says at which stage the connection stopped (name lookup, TCP, handshake, host key, login, session),
why, and what to change. Private keys are never needed and never read.

Usage:
  ssh_doctor.py client.txt auth.log sshd_config authorized_keys namei.txt
  ssh_doctor.py ssh-vvv.txt --user deploy --json
Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
import argparse
import base64
import binascii
import fnmatch
import hashlib
import ipaddress
import json
import os
import re
import struct
import sys
from collections import Counter, OrderedDict

STAGES = OrderedDict([("resolve", "Name lookup"), ("connect", "TCP connection"), ("handshake", "SSH handshake"),
                      ("hostkey", "Host key check"), ("auth", "Login"), ("session", "Session after login")])
LABEL = dict(STAGES, server="Server setup", config="Configuration")
ORDER = list(STAGES) + ["server", "config"]
SEV = {"error": 0, "warning": 1, "info": 2}

KEYTYPE = (r"(?:ssh-(?:ed25519|rsa|dss)|ecdsa-sha2-nistp(?:256|384|521)|sk-ssh-ed25519@openssh\.com|"
           r"sk-ecdsa-sha2-nistp256@openssh\.com|[a-z0-9-]+-cert-v01@openssh\.com)")
KEYTYPE_RE = re.compile("^" + KEYTYPE + "$")
LOCALKEY_RE = re.compile(r"^(?P<bits>\d+) (?P<fp>SHA256:[A-Za-z0-9+/]{43}) (?P<c>.*?) ?\((?P<t>[A-Z0-9-]+)\)\s*$")
FP = r"(?P<fp>SHA256:[A-Za-z0-9+/]{43})"
SMART = "".join(chr(c) for c in (0x201c, 0x201d, 0x2018, 0x2019))
LS_RE = re.compile(r"^(?P<perm>[-dlcbps][rwxsStT-]{9})[.+@]?\s+\d+\s+(?P<o>\S+)\s+(?P<g>\S+)\s+\d+\s+"
                   r"(?:\w{3}\s+\d+\s+(?:\d\d?:\d\d|\d{4})|\d{4}-\d\d-\d\d\s+[\d:.]+(?:\s+[+-]\d{4})?)\s+(?P<name>.+)$")
NAMEI_RE = re.compile(r"^\s*(?P<perm>[-dlcbps][rwxsStT-]{9})[.+@]?\s+(?P<o>\S+)\s+(?P<g>\S+)\s+(?P<name>\S.*)$")
STAT_RE = re.compile(r"^(?P<mode>[0-7]{3,4})\s+(?P<o>\S+)\s+(?P<g>\S+)\s+(?P<name>[/~.].*)$")
SYSLOG_RE = re.compile(r"^.*?\bsshd(?:-session|-auth)?\[\d+\]:\s*")
SERVER_MARK = re.compile(r"sshd(?:-session|-auth)?\[\d+\]:|\[preauth\]|Accepted (?:publickey|password|keyboard)|"
                         r"Failed (?:password|publickey|none) for|Invalid user |Authentication refused:|"
                         r"Server listening on|ROOT LOGIN REFUSED|not allowed because|comm=\"sshd\"|"
                         r"(?:Disconnected from|Connection closed by) (?:invalid |authenticating )?user|"
                         r"no hostkeys available|Could not load host key|MaxStartups|Bind to port|"
                         r"sshd version OpenSSH|userauth-request for user")
CLIENT_MARK = re.compile(r"^debug\d: |^OpenSSH_\d|^(?:ssh|scp|sftp|rsync): |Permission denied[ ,(]|"
                         r"Host key verification failed|REMOTE HOST IDENTIFICATION|exchange_identification|"
                         r"Unable to negotiate with|Received message too long|client_loop: |Load key \"|"
                         r"Too many authentication failures|currently not available|authentication agent|"
                         r"agent has no identities|Could not read from remote repository|successfully authenticated|"
                         r"open failed: |are too open|banner exchange|Please login as the user|Permanently added|"
                         r"Connection to \S+ closed")
SSHD_KEYS = {"port", "permitrootlogin", "passwordauthentication", "pubkeyauthentication", "authorizedkeysfile",
             "allowusers", "denyusers", "allowgroups", "denygroups", "usepam", "subsystem", "hostkey",
             "listenaddress", "strictmodes", "maxauthtries", "maxstartups", "x11forwarding", "printmotd",
             "kbdinteractiveauthentication", "challengeresponseauthentication", "allowtcpforwarding",
             "chrootdirectory", "forcecommand", "clientaliveinterval", "pubkeyacceptedalgorithms", "usedns"}
MULTI = {"allowusers", "allowgroups", "denyusers", "denygroups", "hostkey", "listenaddress", "port", "acceptenv",
         "subsystem", "include", "hostcertificate", "setenv", "identityfile", "localforward", "remoteforward",
         "dynamicforward", "sendenv", "certificatefile"}
MATCH_OK = set("""acceptenv allowagentforwarding allowgroups allowstreamlocalforwarding allowtcpforwarding allowusers
authenticationmethods authorizedkeyscommand authorizedkeyscommanduser authorizedkeysfile authorizedprincipalscommand
authorizedprincipalscommanduser authorizedprincipalsfile banner casignaturealgorithms channeltimeout chrootdirectory
clientalivecountmax clientaliveinterval denygroups denyusers disableforwarding exposeauthinfo forcecommand gatewayports
gssapiauthentication hostbasedacceptedalgorithms hostbasedauthentication hostbasedusesnamefrompacketonly ignorerhosts
include ipqos kbdinteractiveauthentication kerberosauthentication loglevel maxauthtries maxsessions
passwordauthentication permitemptypasswords permitlisten permitopen permitrootlogin permittty permittunnel
permituserrc pubkeyacceptedalgorithms pubkeyauthentication pubkeyauthoptions rdomain refuseconnection rekeylimit
revokedkeys setenv streamlocalbindmask streamlocalbindunlink trustedusercakeys unusedconnectiontimeout
x11displayoffset x11forwarding x11uselocalhost""".split())
LEGACY = {"ssh-rsa", "ssh-dss", "ssh-rsa-cert-v01@openssh.com", "ssh-dss-cert-v01@openssh.com",
          "diffie-hellman-group1-sha1", "diffie-hellman-group14-sha1", "diffie-hellman-group-exchange-sha1",
          "3des-cbc", "aes128-cbc", "aes192-cbc", "aes256-cbc", "blowfish-cbc", "cast128-cbc", "arcfour",
          "arcfour128", "arcfour256", "hmac-md5", "hmac-md5-96", "hmac-sha1-96", "hmac-ripemd160"}
NEG_OPTION = {"host key type": "HostKeyAlgorithms", "key exchange method": "KexAlgorithms", "cipher": "Ciphers",
              "MAC": "MACs"}
GIT_443 = {"github.com": "ssh.github.com", "gitlab.com": "altssh.gitlab.com", "bitbucket.org": "altssh.bitbucket.org"}


class InputError(Exception):
    pass


class Ctx(dict):
    def __missing__(self, k):
        return "<%s>" % k


def short(line, n=170):
    line = line.strip()
    return line if len(line) <= n else line[:n - 3] + "..."


def ver_tuple(v):
    m = re.search(r"OpenSSH_(\d+)\.(\d+)", v or "")
    return (int(m.group(1)), int(m.group(2))) if m else None


# ---------------------------------------------------------------- keys

def key_blob_info(ktype, b64):
    """Return (fingerprint, bits, problem) for a base64 key blob."""
    try:
        blob = base64.b64decode(b64.encode("ascii"), validate=True)
    except (binascii.Error, ValueError, UnicodeEncodeError):
        return None, None, "the base64 part is damaged (a character was lost, added or changed)"
    fp = "SHA256:" + base64.b64encode(hashlib.sha256(blob).digest()).decode("ascii").rstrip("=")
    try:
        n = struct.unpack(">I", blob[:4])[0]
        inner = blob[4:4 + n].decode("ascii")
    except (struct.error, UnicodeDecodeError):
        return fp, None, "the key data is truncated"
    if inner != ktype:
        return fp, None, "the key data says %s but the line says %s (truncated or edited key)" % (inner, ktype)
    if "-cert-" not in ktype:
        off = 4 + n
        while off < len(blob):
            if off + 4 > len(blob):
                return fp, None, "the key data is truncated"
            off += 4 + struct.unpack(">I", blob[off:off + 4])[0]
        if off != len(blob):
            return fp, None, "the key data is truncated"
    bits = None
    if ktype == "ssh-rsa":
        try:
            off = 4 + n
            elen = struct.unpack(">I", blob[off:off + 4])[0]
            off += 4 + elen
            nlen = struct.unpack(">I", blob[off:off + 4])[0]
            mod = blob[off + 4:off + 4 + nlen]
            if len(mod) != nlen:
                return fp, None, "the key data is truncated"
            bits = int(binascii.hexlify(mod), 16).bit_length()
        except struct.error:
            return fp, None, "the key data is truncated"
    return fp, bits, None


def split_options(s):
    i, q = 0, False
    while i < len(s):
        c = s[i]
        if c == "\\" and q:
            i += 2
            continue
        if c == '"':
            q = not q
        elif c in " \t" and not q:
            break
        i += 1
    return s[:i], s[i:].lstrip()


def parse_options(opts):
    out, cur, q = [], "", False
    for c in opts:
        if c == '"':
            q = not q
        if c == "," and not q:
            out.append(cur)
            cur = ""
        else:
            cur += c
    if cur:
        out.append(cur)
    res = OrderedDict()
    for o in out:
        k, _, v = o.partition("=")
        res[k.strip().lower()] = v.strip().strip('"')
    return res


def read_keys(src, text, role):
    keys, problems = [], []
    prev_key, block = False, None
    for n, raw in enumerate(text.split("\n"), 1):
        line = raw.rstrip("\n")
        s = line.strip().lstrip(chr(0xfeff))
        was_key, prev_key = prev_key, False
        if block:
            if s.startswith(block):
                block = None
            continue
        if not s or s.startswith("#"):
            continue
        m = LOCALKEY_RE.match(s)
        if m:
            keys.append({"line": n, "type": m.group("t"), "fp": m.group("fp"), "bits": int(m.group("bits")),
                         "comment": m.group("c"), "options": OrderedDict(), "src": src, "role": "local"})
            continue
        if re.match(r"^-----BEGIN [A-Z ]*PRIVATE KEY-----", s) or s.startswith("PuTTY-User-Key-File"):
            problems.append(("error", "private_key_pasted", n, "line %d is a private key" % n))
            block = "-----END" if s.startswith("-----") else "Private-MAC:"
            continue
        if s.startswith("---- BEGIN SSH2 PUBLIC KEY ----"):
            problems.append(("error", "rfc4716", n, "line %d starts a key in the SSH2/PuTTY public key format" % n))
            block = "---- END SSH2"
            continue
        if s == "The agent has no identities.":
            continue
        if was_key and re.match(r"^[A-Za-z0-9+/=]{4,}(?:\s|$)", s) and not KEYTYPE_RE.match(s.split()[0]):
            problems[:] = [p for p in problems if not (p[1] == "damaged" and p[2] == keys[-1]["line"])]
            problems.append(("error", "wrapped", n, "line %d continues the key on line %d" % (n, keys[-1]["line"])))
            keys[-1]["fp"] = None
            continue
        tok = s.split()
        if KEYTYPE_RE.match(tok[0]):
            opts, rest = "", s
        else:
            opts, rest = split_options(s)
        parts = rest.split(None, 2)
        if len(parts) < 2 or not KEYTYPE_RE.match(parts[0]):
            if any(c in SMART for c in s):
                problems.append(("error", "smart_quotes", n, "line %d has typographic quotes" % n))
            else:
                problems.append(("error", "unreadable", n, "line %d is not a key: %s" % (n, short(s, 60))))
            continue
        ktype, b64 = parts[0], parts[1]
        fp, bits, prob = key_blob_info(ktype, b64.rstrip("\r"))
        key = {"line": n, "type": ktype, "fp": fp, "bits": bits, "comment": (parts[2] if len(parts) > 2 else "").strip(),
               "options": parse_options(opts) if opts else OrderedDict(), "src": src, "role": role}
        if any(c in SMART for c in opts):
            problems.append(("error", "smart_quotes", n, "line %d: the options use typographic quotes" % n))
        if line.endswith("\r"):
            problems.append(("warning", "crlf", n, "line %d ends with a Windows line ending (CR)" % n))
        if prob:
            problems.append(("error", "damaged", n, "line %d: %s" % (n, prob)))
        elif ktype.startswith("ssh-dss"):
            problems.append(("error", "dsa", n, "line %d is a DSA key (ssh-dss)" % n))
        elif bits and bits < 2048:
            problems.append(("error" if bits < 1024 else "warning", "rsa_small", n,
                             "line %d is a %d-bit RSA key" % (n, bits)))
        keys.append(key)
        prev_key = True
    seen = {}
    for k in keys:
        if k["fp"] and k["fp"] in seen and k["role"] == "authorized":
            problems.append(("info", "duplicate", k["line"], "line %d repeats the key on line %d" % (
                k["line"], seen[k["fp"]])))
        seen.setdefault(k["fp"], k["line"])
    return keys, problems


# ---------------------------------------------------------------- permission listings

def perm_to_mode(p):
    mode = 0
    for i, ch in enumerate(p[1:10]):
        if ch not in "-ST":
            mode |= 1 << (8 - i)
    return mode


def read_listing(src, text):
    entries, base, namei_path = [], None, None
    for raw in text.splitlines():
        s = raw.rstrip()
        if not s.strip() or s.startswith("total "):
            continue
        m = re.match(r"^f:\s+(\S.*)$", s)
        if m:
            namei_path, base = m.group(1).strip(), None
            continue
        m = re.match(r"^(/\S*|~\S*):$", s)
        if m:
            base = m.group(1)
            continue
        m = STAT_RE.match(s)
        if m:
            entries.append({"mode": int(m.group("mode"), 8) & 0o7777, "owner": m.group("o"), "group": m.group("g"),
                            "path": m.group("name"), "dir": None})
            continue
        m = LS_RE.match(s)
        if m and namei_path is None:
            name = m.group("name").split(" -> ")[0]
            if base and not name.startswith("/"):
                name = name if name in (".", "..") else base.rstrip("/") + "/" + name
                if name == ".":
                    name = base
                elif name == "..":
                    name = os.path.dirname(base.rstrip("/")) or "/"
            entries.append({"mode": perm_to_mode(m.group("perm")), "owner": m.group("o"), "group": m.group("g"),
                            "path": name, "dir": m.group("perm")[0] == "d"})
            continue
        m = NAMEI_RE.match(s)
        if m and namei_path is not None:
            comp = m.group("name").strip()
            prev = entries[-1]["path"] if entries and entries[-1].get("namei") == namei_path else ""
            path = "/" if comp == "/" else (prev.rstrip("/") + "/" + comp if prev else comp)
            entries.append({"mode": perm_to_mode(m.group("perm")), "owner": m.group("o"), "group": m.group("g"),
                            "path": path, "dir": m.group("perm")[0] == "d", "namei": namei_path})
    if not entries:
        raise InputError("%s: no permission lines found" % src)
    names = [os.path.basename(e["path"]) for e in entries]
    in_ssh = any(n.startswith("authorized_keys") or n.startswith("id_") or n == "known_hosts" for n in names)
    for e in entries:
        if e["path"] == "." and in_ssh:
            e["path"] = "~/.ssh"
        elif e["path"] == ".." and in_ssh:
            e["path"] = "~"
        elif in_ssh and not e["path"].startswith(("/", "~")) and e["path"] not in (".", ".."):
            e["path"] = "~/.ssh/" + e["path"]
    return [e for e in entries if e["path"] not in (".", "..")]


def entry_role(path):
    b = os.path.basename(path.rstrip("/"))
    if b.startswith("authorized_keys"):
        return "authorized_keys"
    if b == ".ssh":
        return "sshdir"
    if re.match(r"^(?:/home/[^/]+|/root|/Users/[^/]+|/var/lib/[^/]+|~[^/]*)$", path.rstrip("/")):
        return "home"
    if b == "config" and "/.ssh/" in path:
        return "client_config"
    if (b.startswith("id_") and not b.endswith(".pub")) or b.endswith((".pem", ".key")):
        return "private_key"
    return None


# ---------------------------------------------------------------- configs

def read_sshd_config(src, text):
    lines = text.splitlines()
    body = [ln for ln in lines if ln.strip() and not ln.strip().startswith("#")]
    effective = len(body) >= 40 and all(re.match(r"^[a-z0-9]+ ", ln) or re.match(r"^[a-z0-9]+$", ln) for ln in body)
    cfg = {"src": src, "effective": effective, "global": OrderedDict(), "dups": [], "match": [], "includes": [],
           "after_include": [], "bad_match": []}
    cur = None
    for n, ln in enumerate(lines, 1):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = re.split(r"\s*=\s*|\s+", s, maxsplit=1)
        k, v = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
        if k == "match" and not effective:
            cur = {"line": n, "criteria": v, "settings": OrderedDict()}
            cfg["match"].append(cur)
            continue
        if cur is not None:
            cur["settings"][k] = (v, n)
            if k not in MATCH_OK:
                cfg["bad_match"].append((parts[0], n, cur["line"]))
            continue
        if k == "include":
            cfg["includes"].append((v, n))
            continue
        if k in cfg["global"]:
            if k in MULTI:
                cfg["global"][k].append((v, n))
            else:
                cfg["dups"].append((parts[0], cfg["global"][k][0], (v, n)))
            continue
        cfg["global"][k] = [(v, n)]
        if cfg["includes"]:
            cfg["after_include"].append((parts[0], v, n))
    return cfg


def cfg_get(cfg, k, default=None):
    if not cfg or k not in cfg["global"]:
        return default
    return cfg["global"][k][0][0]


def cfg_all(cfg, k):
    if not cfg or k not in cfg["global"]:
        return []
    return [w for v, _ in cfg["global"][k] for w in v.split()]


def read_client_config(src, text):
    blocks = [{"patterns": ["*"], "line": 0, "opts": OrderedDict(), "implicit": True}]
    for n, ln in enumerate(text.splitlines(), 1):
        s = ln.strip()
        if not s or s.startswith("#"):
            continue
        parts = re.split(r"\s*=\s*|\s+", s, maxsplit=1)
        k, v = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
        if k == "host":
            blocks.append({"patterns": v.split(), "line": n, "opts": OrderedDict(), "implicit": False})
            continue
        if k == "match":
            blocks.append({"patterns": ["(match %s)" % v], "line": n, "opts": OrderedDict(), "implicit": False})
            continue
        blocks[-1]["opts"].setdefault(k, []).append((parts[0], v, n))
    return {"src": src, "blocks": blocks}


# ---------------------------------------------------------------- logs

def read_client(src, text):
    c = {"src": src, "lines": text.splitlines(), "version": "", "server_version": "", "host": "", "ip": "", "port": "",
         "user": "", "candidates": OrderedDict(), "offered": OrderedDict(), "accepted": OrderedDict(), "methods": "",
         "authed": "", "markers": set(), "exit": None, "missing_ids": [], "tried_password": False}
    for ln in c["lines"]:
        s = ln.strip()
        m = re.match(r"^(OpenSSH_[^,]+?),", s)
        if m and not c["version"]:
            c["version"] = m.group(1)
        m = re.search(r"remote software version (.+)$", s)
        if m:
            c["server_version"] = m.group(1).strip()
            c["markers"].add("connect")
        m = re.search(r"Connecting to (\S+) \[([^\]]+)\] port (\d+)\.", s)
        if m:
            c["host"], c["ip"], c["port"] = m.groups()
            c["markers"].add("resolve")
        m = re.search(r"connect to (?:host|address) (\S+) port (\d+): ", s)
        if m:
            c["host"] = c["host"] or m.group(1)
            c["port"] = c["port"] or m.group(2)
        if "Connection established." in s:
            c["markers"].add("connect")
        m = re.search(r"Authenticating to (\S+?):(\d+) as '([^']*)'", s)
        if m:
            c["user"] = m.group(3)
            c["port"] = c["port"] or m.group(2)
        if "Server host key:" in s:
            c["markers"].add("handshake")
        if re.search(r"is known and matches the|Permanently added|SSH2_MSG_SERVICE_ACCEPT received|"
                     r"Authentications that can continue", s):
            c["markers"].update(("handshake", "hostkey"))
        m = re.search(r"(Will attempt key|Offering public key|Server accepts key): (?P<path>.+?) "
                      r"(?P<t>[A-Z][A-Z0-9-]*) " + FP, s) or \
            re.search(r"(Will attempt key|Offering public key|Server accepts key): (?P<t>[A-Z][A-Z0-9-]*) " + FP +
                      r" (?P<path>.+)$", s)
        if m:
            where = {"Will attempt key": "candidates", "Offering public key": "offered",
                     "Server accepts key": "accepted"}[m.group(1)]
            c[where][m.group("fp")] = (m.group("path").split(" ")[0], m.group("t"))
        m = re.search(r"identity file (\S+) type -1$", s)
        if m and not m.group(1).endswith("-cert"):
            c["missing_ids"].append(m.group(1))
        m = re.search(r"Authentications that can continue: (\S+)", s)
        if m:
            c["methods"] = m.group(1)
        if re.search(r"Next authentication method: (?:password|keyboard-interactive)", s):
            c["tried_password"] = True
        m = re.search(r"Authenticated to \S+ \(.*\) using \"([^\"]+)\"|Authentication succeeded \(([^)]+)\)", s)
        if m:
            c["authed"] = m.group(1) or m.group(2)
            c["markers"].update(("resolve", "connect", "handshake", "hostkey", "auth"))
        if re.search(r"Entering interactive session|Sending command:|Sending subsystem:", s):
            c["markers"].add("session_started")
        m = re.search(r"Exit status (\d+)", s)
        if m:
            c["exit"] = int(m.group(1))
        m = re.match(r"^([\w.-]+)@([\w.-]+): Permission denied", s)
        if m:
            c["user"] = c["user"] or m.group(1)
            c["host"] = c["host"] or m.group(2)
        m = re.match(r"^ssh: Could not resolve hostname ([^:]+):", s)
        if m:
            c["host"] = c["host"] or m.group(1)
    return c


def read_server(src, text):
    out = []
    for ln in text.splitlines():
        if not ln.strip():
            continue
        msg = SYSLOG_RE.sub("", ln).strip()
        msg = re.sub(r"^debug\d: ", "", msg)
        out.append((ln.rstrip(), msg))
    return {"src": src, "lines": out}


# ---------------------------------------------------------------- loading

def classify(text, base, prefix):
    if prefix:
        return prefix
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None
    low = base.lower()
    if lines[0].startswith("f: ") or (sum(1 for ln in lines if LS_RE.match(ln.strip()) or STAT_RE.match(ln.strip()) or
                                          ln.startswith("total ")) >= max(1, len(lines) * 0.6)):
        return "listing"
    keyish = sum(1 for ln in lines if re.search(r"(?:^|\s)" + KEYTYPE + r"\s+AAAA", ln) or
                 LOCALKEY_RE.match(ln.strip()) or re.match(r"^(?:---- BEGIN SSH2|-----BEGIN [A-Z ]*PRIVATE)", ln))
    if keyish or "agent has no identities" in text:
        if "known_hosts" in low:
            return "known_hosts"
        if "authorized_keys" in low or any(re.match(r'^\s*(?:from|command|restrict|no-|cert-authority|environment|'
                                                    r'permitopen|principals|expiry-time)', ln) for ln in lines):
            return "authorized"
        if all(re.match(r"^[|\[\w.,:*-]+\s+" + KEYTYPE + r"\s+AAAA", ln) and
               not KEYTYPE_RE.match(ln.split()[0]) for ln in lines if not ln.startswith("#")):
            return "known_hosts"
        return "local_keys"
    words = [re.split(r"\s*=\s*|\s+", ln.strip(), maxsplit=1)[0].lower() for ln in lines]
    sshd = sum(1 for w in words if w in SSHD_KEYS)
    sshd_only = sum(1 for w in words if w in SSHD_KEYS and w != "port")
    srv = sum(1 for ln in lines if SERVER_MARK.search(ln))
    cli = sum(1 for ln in lines if CLIENT_MARK.search(ln.strip()) and not SERVER_MARK.search(ln))
    if not srv and not cli and ("host" in words or ("match" in words and not sshd_only)) and re.search(
            r"(?im)^\s*(?:HostName|User|IdentityFile|Port|ProxyJump|IdentitiesOnly|ForwardAgent|"
            r"ServerAliveInterval|StrictHostKeyChecking|PubkeyAcceptedAlgorithms)\s", text):
        return "client_config"
    if sshd >= 2 and sshd_only and not srv and not cli:
        return "sshd_config"
    if re.search(r"sshd version OpenSSH|userauth-request for user", text):
        return "server_log"
    if srv and srv >= cli:
        return "server_log"
    if cli:
        return "client"
    return None


def load(paths):
    st = {"client": [], "server": [], "sshd": None, "client_cfg": None, "keys": [], "key_problems": [],
          "listing": [], "files": []}
    for arg in paths:
        prefix, path = None, arg
        m = re.match(r"^(client|server|authorized|local|listing|sshd|config):(.+)$", arg)
        if m and not os.path.exists(arg):
            prefix = {"client": "client", "server": "server_log", "authorized": "authorized", "local": "local_keys",
                      "listing": "listing", "sshd": "sshd_config", "config": "client_config"}[m.group(1)]
            path = m.group(2)
        try:
            with open(path, "rb") as fh:
                text = fh.read().decode("utf-8", "replace")
        except (IOError, OSError) as e:
            raise InputError("Cannot read %s: %s" % (path, e.strerror or e))
        base = os.path.basename(path)
        kind = classify(text, base, prefix)
        if kind == "client":
            st["client"].append(read_client(base, text))
        elif kind == "server_log":
            st["server"].append(read_server(base, text))
        elif kind == "sshd_config":
            st["sshd"] = read_sshd_config(base, text)
        elif kind == "client_config":
            st["client_cfg"] = read_client_config(base, text)
        elif kind in ("authorized", "local_keys"):
            keys, probs = read_keys(base, text, "authorized" if kind == "authorized" else "local")
            st["keys"] += keys
            st["key_problems"] += [(base, kind) + p for p in probs]
        elif kind == "listing":
            st["listing"] += read_listing(base, text)
        elif kind == "known_hosts":
            pass
        else:
            raise InputError("%s: not recognised. Expected ssh/scp/sftp/git client output (ideally ssh -vvv), sshd "
                             "log lines (auth.log, secure, journalctl), sshd_config or sshd -T output, ~/.ssh/config, "
                             "authorized_keys or .pub files, ssh-add -l output, or namei -l / ls -la listings." % base)
        st["files"].append(OrderedDict([("file", base), ("type", kind)]))
    return st


# ---------------------------------------------------------------- report

class Report(object):
    def __init__(self):
        self.findings, self.seen = [], set()

    def add(self, stage, sev, fid, title, explanation, evidence=(), fixes=(), rank=5, key=None):
        k = (fid, key if key is not None else title)
        if k in self.seen:
            f = next(x for x in self.findings if x["_key"] == k)
            f["evidence"] += [e for e in evidence if e and e not in f["evidence"]]
            return
        self.seen.add(k)
        self.findings.append(OrderedDict([("_key", k), ("stage", stage), ("severity", sev), ("id", fid), ("title", title),
                                          ("explanation", explanation), ("evidence", [e for e in evidence if e]),
                                          ("fixes", [f for f in fixes if f]), ("rank", rank)]))

    def ids(self):
        return set(f["id"] for f in self.findings)

    def at(self, stage, sev=("error", "warning")):
        return [f for f in self.findings if f["stage"] == stage and f["severity"] in sev]


def git_host_fix(host, port):
    if host in GIT_443 and str(port or "22") == "22":
        return ("If your network blocks port 22, use port 443 in ~/.ssh/config:\n\n    Host %s\n      HostName %s\n"
                "      Port 443\n      User git" % (host, GIT_443[host]))
    return None


def check_client(c, st, ctx, rep):
    for i, ln in enumerate(c["lines"]):
        s = ln.strip()
        ev = "%s: %s" % (c["src"], short(s))
        host, port = ctx["host"], ctx["port"]
        m = re.search(r"Could not resolve hostname ([^:]+): (.+)$", s)
        if m:
            rep.add("resolve", "error", "dns", "The name %s does not resolve" % m.group(1),
                    "The client could not turn the host name into an address (%s). Usually a typo, a Host alias in "
                    "~/.ssh/config whose HostName is wrong, a DNS record that does not exist yet, or no DNS inside a "
                    "container or CI runner." % m.group(2).strip(), [ev],
                    ["Check the name: getent hosts %s (or nslookup %s)" % (m.group(1), m.group(1)),
                     "If it is an alias, check its Host and HostName lines in ~/.ssh/config (ssh -G %s | grep -i "
                     "hostname shows what ssh uses)." % m.group(1),
                     "Use the IP address to test while DNS is fixed."], rank=2)
        m = re.search(r"connect to (?:host|address) (\S+) port (\d+): (.+)$", s)
        if m:
            h, p, why = m.groups()
            gf = git_host_fix(ctx["host"] or h, p)
            if "refused" in why.lower():
                rep.add("connect", "error", "refused", "Nothing accepts connections on %s port %s" % (h, p),
                        "The host answered but refused the connection: sshd is not running, listens on another port "
                        "or address, or a firewall rejects the port.", [ev],
                        ["On the server console: sudo systemctl status ssh (Debian/Ubuntu) or sudo systemctl status "
                         "sshd (RHEL, Fedora, Arch), and sudo ss -tlnp | grep ssh to see the port it listens on.",
                         "sudo sshd -t checks the configuration; one bad line stops sshd from starting.",
                         "Ubuntu 22.10 and later start sshd from ssh.socket: after changing Port, run sudo systemctl "
                         "daemon-reload && sudo systemctl restart ssh.socket.", gf], rank=2)
            elif "timed out" in why.lower():
                rep.add("connect", "error", "timeout", "Connection to %s port %s timed out" % (h, p),
                        "Packets are dropped on the way: a firewall or cloud security group does not allow the port "
                        "from your address, the IP is wrong, the machine is off, or your network blocks outgoing "
                        "port %s." % p, [ev],
                        ([gf] if gf else
                         ["Check the cloud firewall or security group allows TCP %s from your public IP, and the host "
                          "firewall (sudo ufw status, sudo firewall-cmd --list-all)." % p]) +
                        ["Test the port: nc -vz %s %s, and try once from another network (a phone hotspot)." % (h, p)],
                        rank=2)
            elif "no route" in why.lower():
                rep.add("connect", "error", "no_route", "No route to %s" % h,
                        "The host is down or a firewall rejects the port with an ICMP message (firewalld's default "
                        "reject looks like this).", [ev],
                        ["sudo firewall-cmd --permanent --add-service=ssh && sudo firewall-cmd --reload (or the port "
                         "you use), and check the machine is up."], rank=2)
            elif "unreachable" in why.lower():
                sev = "warning" if ":" in h and ("connect" in c["markers"] or "Connection established" in
                                                 "\n".join(c["lines"])) else "error"
                rep.add("connect", sev, "net_unreachable", "Network unreachable for %s" % h,
                        "Your machine has no route to that address. With an IPv6 address this usually means the "
                        "network has no IPv6; ssh then tries the next address.", [ev],
                        ["Force IPv4: ssh -4 ..., or AddressFamily inet in ~/.ssh/config."], rank=3)
        m = re.search(r"(?:kex|ssh)_exchange_identification: (?:read: )?(.+)$", s)
        if m:
            rep.add("handshake", "error", "kex_reset", "The server closed the connection before the SSH greeting",
                    "TCP connected, then the server side dropped it (%s) before sending its banner. Usual causes: "
                    "sshd is throttling unauthenticated connections (MaxStartups, typical during a brute-force "
                    "attack), your address is banned by fail2ban, sshguard, DenyHosts or /etc/hosts.deny, sshd "
                    "cannot start the session process, or the port leads to a proxy that is not sshd." %
                    m.group(1).strip(), [ev],
                    ["Read the server log at the time you connected (sudo journalctl -u ssh -u sshd --since \"10 min "
                     "ago\").", "fail2ban: sudo fail2ban-client status sshd; unban with sudo fail2ban-client set sshd "
                     "unbanip YOUR_IP. Also check /etc/hosts.deny.",
                     "If the log says past MaxStartups, the server is being scanned: limit password logins and "
                     "rate-limit the port (see the MaxStartups finding if present)."], rank=2)
        m = re.search(r"banner exchange: Connection to (\S+) port (\d+): (.+)$", s)
        if m:
            invalid = "invalid format" in m.group(3)
            rep.add("handshake", "error", "not_ssh" if invalid else "banner_timeout",
                    "Port %s on %s does not speak SSH" % (m.group(2), m.group(1)) if invalid else
                    "No SSH greeting from %s port %s" % (m.group(1), m.group(2)),
                    "Something answered on the port but sent no valid SSH banner: it is a web server, TLS proxy or "
                    "another service, or sshd is overloaded." if invalid else
                    "The TCP connection opened but sshd never sent its banner: it is overloaded or hung, or a "
                    "middlebox holds the connection.", [ev],
                    ["Check which port sshd listens on (sudo ss -tlnp | grep ssh) and use that port with -p."], rank=2)
        m = re.search(r"Unable to negotiate with (\S+) port (\d+): no matching (.+?) found\. Their offer: (\S+)", s)
        if m:
            what, offer = m.group(3), m.group(4).split(",")
            opt = NEG_OPTION.get(what, "the matching option")
            legacy = all(o in LEGACY for o in offer)
            rep.add("handshake", "error", "negotiate", "No common %s with the server" % what,
                    ("The server only offers %s, which current OpenSSH clients disable because it is weak (old "
                     "routers, switches, NAS boxes and servers before OpenSSH 7 do this)." % ", ".join(offer))
                    if legacy else
                    ("The server offers %s, but your client is limited to other algorithms by a %s setting on the "
                     "command line or in ssh_config." % (", ".join(offer), opt)), [ev],
                    (["Allow it for this host only, in ~/.ssh/config:\n\n    Host %s\n      %s +%s" % (
                        host or m.group(1), opt, offer[0]),
                      "Better: update the server or device firmware so it offers modern algorithms."] if legacy else
                     ["Remove the %s override (check ~/.ssh/config, /etc/ssh/ssh_config and -o options); ssh -G %s "
                      "| grep -i %s shows the value in use." % (opt, host or m.group(1), opt.lower())]), rank=2)
        if "REMOTE HOST IDENTIFICATION HAS CHANGED" in s:
            block = "\n".join(c["lines"][i:i + 20])
            off = re.search(r"Offending (\S+) key in (\S+):(\d+)", block)
            hk = re.search(r"Host key for (\S+) has changed", block)
            fpm = re.search(r"key sent by the remote host is\.?\s*\n?\s*" + FP, block)
            h = hk.group(1) if hk else (host if str(port or "22") == "22" else "[%s]:%s" % (host, port))
            rep.add("hostkey", "error", "host_key_changed", "The server's host key changed for %s" % h,
                    "Your known_hosts has a different key for this host. Expected after reinstalling the server, "
                    "rebuilding a VM or reusing an IP; otherwise someone may be intercepting the connection.",
                    [ev, "%s line %s holds the old %s key" % (off.group(2), off.group(3), off.group(1)) if off else "",
                     "new key: %s" % fpm.group("fp") if fpm else ""],
                    ["Confirm the new key on the server console first: ssh-keygen -lf "
                     "/etc/ssh/ssh_host_ed25519_key.pub must print %s." % (fpm.group("fp") if fpm else
                                                                          "the fingerprint ssh showed"),
                     "Then remove the old entry: ssh-keygen -R '%s'%s" % (
                         h, (" -f %s" % off.group(2)) if off else ""),
                     "If you cannot confirm the change, do not connect."], rank=1)
        m = re.search(r"No (\S+) host key is known for (\S+) and you have requested strict checking", s)
        if m or (s == "Host key verification failed." and "REMOTE HOST IDENTIFICATION" not in "\n".join(c["lines"])):
            h = m.group(2) if m else (host or "HOST")
            hn = re.sub(r"^\[(.+)\]:\d+$", r"\1", h)
            hp = re.sub(r"^\[.+\]:(\d+)$", r"\1", h) if h.startswith("[") else (port or "22")
            rep.add("hostkey", "error", "host_unknown", "The host %s is not in known_hosts" % h,
                    "ssh is set to refuse unknown hosts (StrictHostKeyChecking yes or BatchMode), or there is no "
                    "terminal to answer the yes/no question, as in CI jobs, cron and git run by other programs.",
                    [ev],
                    ["Add the key from a trusted network: ssh-keyscan -p %s -t ed25519 %s >> ~/.ssh/known_hosts, "
                     "then compare ssh-keygen -lf ~/.ssh/known_hosts with the fingerprint shown on the server "
                     "(ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub)." % (hp, hn),
                     "In CI, store that known_hosts line as a secret and write it to ~/.ssh/known_hosts before "
                     "connecting. Avoid StrictHostKeyChecking=no."], rank=2, key=c["src"])
        m = re.search(r"Bad owner or permissions on (\S+)", s)
        if m:
            rep.add("config", "error", "config_perms", "ssh refuses its config file %s" % m.group(1),
                    "The client config must be owned by you and not writable by group or others.", [ev],
                    ["chmod 600 %s && chown $USER %s" % (m.group(1), m.group(1))], rank=1)
        m = re.search(r"Permissions (?:(0\d+) )?for '([^']+)' are too open|Bad permissions\. Try removing "
                      r"permissions for user: (.+?) on file (\S+?)\.?$", s)
        if m:
            f = m.group(2) or m.group(4)
            win = bool(re.match(r"^[A-Za-z]:[\\/]", f))
            rep.add("auth", "error", "key_perms", "ssh ignores the private key %s: its permissions are too open" % f,
                    "Private keys must be readable only by you%s, so ssh skips this key." % (
                        " (mode %s now)" % m.group(1) if m.group(1) else ""), [ev],
                    (["icacls \"%s\" /inheritance:r" % f, "icacls \"%s\" /grant:r \"%%USERNAME%%:R\"" % f] if win
                     else ["chmod 600 '%s'" % f]), rank=2, key=f)
        m = re.search(r"Load key \"([^\"]+)\": (.+)$", s)
        if m and "bad permissions" not in m.group(2):
            f, why = m.groups()
            if "passphrase" in why:
                rep.add("auth", "error", "key_passphrase", "Wrong passphrase for %s" % f, "", [ev],
                        ["Check the passphrase with ssh-keygen -y -f '%s'." % f], rank=2)
            else:
                rep.add("auth", "error", "key_format", "ssh cannot read the private key %s (%s)" % (f, why),
                        "Usual causes: Windows line endings (CRLF), a missing final newline or lost line breaks "
                        "after pasting the key into a CI secret or environment variable, a PuTTY .ppk file, or a "
                        "public key passed with -i.", [ev],
                        ["Test it: ssh-keygen -y -f '%s' prints the public key when the file is fine." % f,
                         "Strip CR characters: tr -d '\\r' < '%s' > key.tmp && mv key.tmp '%s' && chmod 600 '%s'" % (
                             f, f, f),
                         "In CI, write the secret with a final newline: printf '%%s\\n' \"$SSH_PRIVATE_KEY\" > "
                         "'%s' && chmod 600 '%s'" % (f, f),
                         "Convert a PuTTY key: puttygen key.ppk -O private-openssh -o '%s'" % f], rank=2, key=f)
        m = re.search(r"Warning: Identity file (.+?) not accessible: (.+?)\.?$|no such identity: (.+?): (.+)$", s)
        if m:
            f = m.group(1) or m.group(3)
            rep.add("auth", "error", "key_missing", "The key file %s does not exist" % f,
                    "ssh was told to use this file (-i or IdentityFile) but cannot open it.", [ev],
                    ["Check the path; ~ is not expanded inside quotes in some shells and CI files. In CI, check the "
                     "step that writes the key ran first."], rank=2, key=f)
        if re.search(r"no mutual signature (?:algorithm|supported)|Skipping ssh-rsa key .*(?:not supported by server|"
                     r"not in PubkeyAcceptedAlgorithms)", s):
            sv = ver_tuple(c["server_version"])
            rep.add("auth", "error", "rsa_sha1", "Your RSA key is never offered: the server only takes SHA-1 RSA "
                    "signatures", "OpenSSH 8.8 and later clients no longer sign with ssh-rsa (SHA-1). The server "
                    "%s only accepts that (servers before OpenSSH 7.2, or a PubkeyAcceptedAlgorithms setting that "
                    "lists only ssh-rsa), so your client skips the key." % (
                        c["server_version"] or "") + (" Its version is older than 7.2." if sv and sv < (7, 2) else ""),
                    [ev],
                    ["Best: update OpenSSH on the server, or use an Ed25519 key (servers 6.5 and later): ssh-keygen "
                     "-t ed25519, then add the new .pub to the server.",
                     "Workaround for this host only, in ~/.ssh/config:\n\n    Host %s\n      PubkeyAcceptedAlgorithms "
                     "+ssh-rsa\n      HostkeyAlgorithms +ssh-rsa" % (host or "HOST"),
                     "If the server is current, remove the PubkeyAcceptedAlgorithms line from its sshd_config."],
                    rank=2)
        if re.search(r"You're using an RSA key with SHA-1, which is no longer allowed", s):
            rep.add("auth", "error", "rsa_sha1_client", "The server refuses SHA-1 RSA signatures from your client",
                    "Your SSH client (or library: old OpenSSH, PuTTY, libssh2, JSch, paramiko) signs with ssh-rsa "
                    "SHA-1, which the server no longer accepts.", [ev],
                    ["Update the client, or create an Ed25519 key (ssh-keygen -t ed25519) and add it to your "
                     "account."], rank=2)
        if re.search(r"Too many authentication failures", s):
            n = len(c["offered"]) or len(c["candidates"])
            mx = cfg_get(st["sshd"], "maxauthtries")
            rep.add("auth", "error", "too_many", "The server cut you off after too many key attempts",
                    "sshd stops after MaxAuthTries failed attempts per connection (%s). Your client offered %s, none "
                    "accepted: ssh tries every key in the agent and the default files before the one you meant." % (
                        "set to %s" % mx if mx else "6 unless changed", "%d keys" % n if n else "several keys"),
                    [ev] + ["offered: %s" % p for p, _ in list(c["offered"].values())[:8]],
                    ["Offer only the right key: ssh -o IdentitiesOnly=yes -i ~/.ssh/the_key %s@%s" % (
                        ctx["user"] or "user", host or "host"),
                     "Make it permanent in ~/.ssh/config:\n\n    Host %s\n      IdentityFile ~/.ssh/the_key\n      "
                     "IdentitiesOnly yes" % (host or "HOST"),
                     "Or remove keys you do not need from the agent: ssh-add -l, then ssh-add -d FILE."], rank=1)
        m = re.search(r"sign_and_send_pubkey: signing failed for (\S+) \"([^\"]+)\"(?: from agent)?: (.+)$", s)
        if m:
            rep.add("auth", "error", "agent_sign", "The agent would not sign with %s" % m.group(2),
                    "The server accepted the key, but the agent refused to sign (%s): the key needs a confirmation "
                    "or a touch/PIN on a hardware key, the agent is a different one (GNOME Keyring, gpg-agent, a "
                    "password manager) that dropped the key, or it was added with a lifetime that expired." %
                    m.group(3), [ev],
                    ["ssh-add -l to list what the agent holds; remove and add the key again: ssh-add -d KEY; "
                     "ssh-add KEY.", "Touch the security key if it blinks; check the password manager's SSH agent "
                     "prompt."], rank=2)
        if re.search(r"Could not open a connection to your authentication agent|Error connecting to agent", s):
            rep.add("auth", "warning", "no_agent", "No SSH agent is running in this shell",
                    "ssh-add cannot reach an agent, so keys you meant to add are not available.", [ev],
                    ["Start one: eval \"$(ssh-agent -s)\" and then ssh-add ~/.ssh/KEY.",
                     "Windows: Get-Service ssh-agent | Set-Service -StartupType Automatic; Start-Service ssh-agent"],
                    rank=4)
        m = re.search(r"Please login as the user \"([^\"]+)\" rather than the user \"([^\"]+)\"", s)
        if m:
            rep.add("auth", "error", "cloud_user", "Log in as %s, not %s" % (m.group(1), m.group(2)),
                    "Cloud images block direct logins as %s with a message and point to the default user." %
                    m.group(2), [ev], ["ssh %s@%s, then use sudo." % (m.group(1), host or "HOST")], rank=1)
        if re.search(r"Permission denied, please try again\.", s):
            rep.add("auth", "error", "password_wrong", "The password was refused",
                    "Wrong password, a locked or expired account, or PAM refusing the login; the server log says "
                    "which.", [ev], ["Check the server log for Failed password lines for this user."], rank=4)
        m = re.search(r"Received message too long (\d+)", s)
        if m:
            raw = struct.pack(">I", int(m.group(1)) & 0xffffffff)
            text = "".join(ch if 32 <= ord(ch) < 127 else "?" for ch in raw.decode("latin-1"))
            rep.add("session", "error", "msg_too_long", "The server prints text in non-interactive sessions, which "
                    "breaks sftp and scp", "sftp and scp (which uses the SFTP protocol since OpenSSH 9.0) read the "
                    "first bytes of the session as a packet length. %s decodes to the text \"%s\": a shell startup "
                    "file or ~/.ssh/rc printed something." % (m.group(1), text), [ev],
                    ["Make startup files quiet unless interactive: put [[ $- == *i* ]] || return at the top of "
                     "~/.bashrc, and move echo, fortune or motd scripts below it.",
                     "Check ~/.bashrc, ~/.profile, ~/.bash_profile, ~/.zshenv, /etc/bash.bashrc, ~/.ssh/rc and any "
                     "ForceCommand. Test: ssh %s@%s true | od -c | head must print nothing." % (
                         ctx["user"] or "user", host or "host")], rank=1)
        if "This account is currently not available." in s:
            rep.add("session", "error", "nologin", "The account has no login shell",
                    "Login worked, but the user's shell is nologin or false, so the session ends at once.", [ev],
                    ["If shell access is wanted: sudo usermod -s /bin/bash %s" % (ctx["user"] or "USER"),
                     "If the account is meant for file transfer only, use sftp instead of ssh."], rank=1)
        m = re.search(r"channel \d+: open failed: (administratively prohibited|connect failed): (.+)$", s)
        if m or "stdio forwarding failed" in s:
            prohibited = m is None or m.group(1).startswith("admin")
            ev2 = []
            if prohibited and st["sshd"]:
                for k in ("allowtcpforwarding", "disableforwarding", "permitopen"):
                    if cfg_get(st["sshd"], k):
                        ev2.append("%s: %s %s" % (st["sshd"]["src"], k, cfg_get(st["sshd"], k)))
            rep.add("session", "error", "forward_prohibited" if prohibited else "forward_connect",
                    "The server or jump host refused the port forward" if prohibited else
                    "The server or jump host could not reach the forward target",
                    ("Forwarding is turned off for this login: AllowTcpForwarding no, DisableForwarding yes, a "
                     "PermitOpen list, or restrict / no-port-forwarding in authorized_keys. ProxyJump needs it on "
                     "the jump host.") if prohibited else
                    ("The connection to the target failed from the server's side (%s): wrong target host or port, "
                     "or a firewall between the jump host and the target." % (m.group(2) if m else "")),
                    [ev] + ev2,
                    (["On the jump host: AllowTcpForwarding yes (globally or in a Match User block), remove "
                      "no-port-forwarding/restrict from the key's options, then sudo systemctl reload ssh."]
                     if prohibited else ["From the jump host, test the target: nc -vz TARGET PORT."]), rank=1)
        if re.search(r"client_loop: send disconnect: Broken pipe|Timeout, server \S+ not responding|"
                     r"Read from remote host .*: Connection reset by peer|Connection to \S+ closed by remote host",
                     s) and "auth" in c["markers"]:
            rep.add("session", "warning", "idle_drop", "The connection dropped after login",
                    "An idle connection was cut by a NAT router, firewall or VPN, or the server closed it "
                    "(ClientAliveInterval, a reboot, or a forced command ending).", [ev],
                    ["Send keepalives, in ~/.ssh/config:\n\n    Host *\n      ServerAliveInterval 30\n      "
                     "ServerAliveCountMax 4", "Run long jobs inside tmux or screen."], rank=5)
        if "PTY allocation request failed" in s:
            rep.add("session", "warning", "pty", "The server did not give a terminal",
                    "A forced command, no-pty or restrict in authorized_keys, PermitTTY no, or a container without "
                    "/dev/pts.", [ev], ["Use ssh -T for commands, or remove no-pty/restrict from the key line."],
                    rank=5)
        m = re.search(r"Could not chdir to home directory (\S+): (.+)$", s)
        if m:
            rep.add("session", "warning", "no_home", "The home directory %s is missing or unreadable" % m.group(1),
                    "Login worked but sshd could not enter the home directory (%s), so keys and startup files "
                    "there are not used." % m.group(2), [ev],
                    ["sudo mkdir -p %s && sudo chown %s: %s (or enable pam_mkhomedir for directory users)." % (
                        m.group(1), ctx["user"] or "USER", m.group(1))], rank=5)
        if re.search(r"subsystem request failed on channel", s):
            rep.add("session", "error", "sftp_subsystem", "The server has no working SFTP subsystem",
                    "sshd could not start the sftp subsystem.", [ev],
                    ["In sshd_config use: Subsystem sftp internal-sftp, then sudo systemctl reload ssh."], rank=2)
        m = re.search(r"ERROR: Permission to (\S+) denied to (.+?)\.?$|ERROR: Repository not found", s)
        if m:
            who = re.search(r"Hi (\S+?)! You've successfully authenticated|Welcome to GitLab, @(\S+?)!|"
                            r"logged in as (\S+)", "\n".join(c["lines"]))
            rep.add("session", "error", "git_repo_access", "That key has no access to the repository",
                    "SSH login worked, but the key belongs to another account than the one with access%s, or it is a "
                    "deploy key, which works for one repository and is read-only unless write access was "
                    "allowed." % (" (it logged in as %s)" % next(g for g in who.groups() if g) if who else ""), [ev],
                    ["See which account the key belongs to: ssh -T git@%s" % (host or "github.com"),
                     "Use one Host alias per key in ~/.ssh/config (IdentityFile plus IdentitiesOnly yes) and point "
                     "the remote at it: git remote set-url origin git@ALIAS:OWNER/REPO.git"], rank=1)


def check_server(sv, st, ctx, rep):
    agg = {"invalid": Counter(), "badpass": Counter(), "accepted": [], "failed_keys": [], "found_keys": [],
           "listening": [], "ips_for_user": Counter(), "users": Counter()}
    for raw, msg in sv["lines"]:
        ev = "%s: %s" % (sv["src"], short(raw))
        m = re.search(r"Authentication refused: bad ownership or modes for (directory|file) (\S+)", msg)
        if m:
            path = m.group(2)
            role = entry_role(path)
            fix = "chmod go-w %s" % path if m.group(1) == "directory" else "chmod 600 %s" % path
            if role == "sshdir":
                fix = "chmod 700 %s" % path
            rep.add("auth", "error", "srv_modes", "sshd refuses the keys: bad ownership or modes for %s" % path,
                    "With StrictModes (the default), sshd ignores authorized_keys when the file, ~/.ssh or the home "
                    "directory is writable by group or others, or owned by someone other than the user or root.",
                    [ev], ["sudo %s" % fix, "Usual safe modes: home 755 or 750, ~/.ssh 700, authorized_keys 600, "
                           "all owned by the user: sudo chown -R USER: ~USER/.ssh"], rank=1, key=path)
        m = re.search(r"User (\S+) (?:from (\S+) )?not allowed because (.+)$", msg)
        if m:
            u, ip, why = m.groups()
            why = why.strip()
            agg["users"][u] += 1
            if "AllowUsers" in why or "DenyUsers" in why:
                fx = ["Add %s to AllowUsers (or remove it from DenyUsers) in sshd_config and in every file in "
                      "/etc/ssh/sshd_config.d/; sudo sshd -T | grep -iE 'allowusers|denyusers' shows the result; "
                      "then sudo systemctl reload ssh." % u]
            elif "Groups" in why:
                fx = ["Add the user to an allowed group (sudo usermod -aG GROUP %s) or change AllowGroups/DenyGroups, "
                      "then reload sshd." % u]
            elif "locked" in why:
                fx = ["Unlock key logins without setting a password: sudo usermod -p '*' %s" % u,
                      "Or set a password (sudo passwd %s), or turn on UsePAM yes where the system uses PAM." % u]
            elif "shell" in why:
                fx = ["Give the user an installed shell: sudo usermod -s /bin/bash %s" % u]
            else:
                fx = []
            rep.add("auth", "error", "srv_not_allowed", "sshd does not allow %s: %s" % (u, why),
                    "This is decided before any key or password is checked, so every attempt fails the same way." +
                    (" With UsePAM no, sshd refuses accounts whose password field is locked (starts with !), even "
                     "for key logins." if "locked" in why else ""), [ev], fx, rank=1, key=u + why)
        m = re.search(r"ROOT LOGIN REFUSED FROM (\S+)", msg)
        if m:
            rep.add("auth", "error", "srv_root", "sshd refuses root logins",
                    "PermitRootLogin is no (or forced-commands-only, or prohibit-password and you used a password).",
                    [ev], ["Log in as a normal user and use sudo.",
                           "If root key logins are wanted: PermitRootLogin prohibit-password, then reload sshd."],
                    rank=1)
        m = re.search(r"Invalid user (\S*) from (\S+)", msg)
        if m:
            agg["invalid"][m.group(2)] += 1
            if ctx["user"] and m.group(1) == ctx["user"]:
                rep.add("auth", "error", "srv_invalid_user", "The user %s does not exist on this server" % m.group(1),
                        "sshd says Invalid user: no such account (names are case-sensitive).", [ev],
                        ["Check the name: getent passwd %s on the server. Cloud images use ubuntu, ec2-user, "
                         "admin, debian, rocky, azureuser and similar." % m.group(1)], rank=1)
        m = re.search(r"Failed password for (invalid user )?(\S+) from (\S+)", msg)
        if m:
            agg["badpass"][m.group(3)] += 1
            agg["users"][m.group(2)] += 1
        m = re.search(r"Failed publickey for (?:invalid user )?(\S+) from (\S+) port \d+ ssh2: (\S+) " + FP, msg)
        if m:
            agg["failed_keys"].append((m.group(1), m.group(2), m.group(3), m.group("fp")))
            agg["ips_for_user"][(m.group(1), m.group(2))] += 1
            agg["users"][m.group(1)] += 1
        m = re.search(r"Accepted (\S+) for (\S+) from (\S+) port \d+(?: ssh2(?:: (\S+) " + FP + ")?)?", msg)
        if m:
            agg["accepted"].append((m.group(2), m.group(3), m.group(1), m.group("fp")))
            agg["ips_for_user"][(m.group(2), m.group(3))] += 1
        m = re.search(r"Accepted key (\S+) " + FP + r" found at (\S+):(\d+)", msg)
        if m:
            agg["found_keys"].append((m.group("fp"), m.group(3), m.group(4)))
        m = re.search(r"Connection closed by (?:authenticating|invalid) user (\S+) (\S+) port", msg)
        if m:
            agg["ips_for_user"][(m.group(1), m.group(2))] += 1
            agg["users"][m.group(1)] += 1
        m = re.search(r"maximum authentication attempts exceeded for (?:invalid user )?(\S+) from (\S+)", msg)
        if m and (not ctx["user"] or m.group(1) == ctx["user"]):
            rep.add("auth", "error", "too_many", "The server cut you off after too many key attempts",
                    "sshd stops after MaxAuthTries attempts (%s) per connection; the client offered more keys than "
                    "that before the right one." % cfg_get(st["sshd"], "maxauthtries", "6"), [ev],
                    ["On the client: ssh -o IdentitiesOnly=yes -i ~/.ssh/the_key ..., or IdentitiesOnly yes with "
                     "IdentityFile in ~/.ssh/config."], rank=1)
        m = re.search(r"userauth_pubkey: (?:key type|signature algorithm) (\S+) not in PubkeyAcceptedAlgorithms", msg)
        if m:
            rep.add("auth", "error", "srv_alg", "The server refuses the client's %s signatures" % m.group(1),
                    "OpenSSH 8.8 and later servers refuse ssh-rsa (SHA-1) signatures. The client is old (OpenSSH "
                    "before 7.2, old PuTTY, libssh2, JSch or paramiko).", [ev],
                    ["Update the client or give it an Ed25519 key.",
                     "Last resort on the server, for that client only: a Match Address block with "
                     "PubkeyAcceptedAlgorithms +ssh-rsa."], rank=1)
        m = re.search(r"Unable to negotiate with (\S+) port \d+: no matching (.+?) found\. Their offer: (\S+)", msg)
        if m:
            rep.add("handshake", "warning", "srv_negotiate", "A client at %s offers only old %s algorithms" % (
                m.group(1), m.group(2)), "The client's offer (%s) has nothing this server still allows." %
                m.group(3), [ev], ["Update that client; only if impossible, allow the algorithm for its address "
                                   "in a Match Address block."], rank=3, key=m.group(1) + m.group(2))
        if re.search(r"Could not load host key: (\S+)", msg):
            rep.add("server", "warning", "srv_hostkey", "sshd cannot load a host key",
                    "A HostKey file is missing or unreadable.", [ev],
                    ["sudo ssh-keygen -A creates the missing host keys; then restart sshd."], rank=3)
        if "no hostkeys available" in msg:
            rep.add("server", "error", "srv_no_hostkeys", "sshd has no host keys and exits",
                    "Common after cloning an image or cleaning /etc/ssh.", [ev],
                    ["sudo ssh-keygen -A && sudo systemctl restart ssh"], rank=1)
        m = re.search(r"Bind to port (\d+) on (\S+) failed: (.+)$", msg)
        if m:
            rep.add("server", "warning", "srv_bind", "sshd could not listen on port %s (%s)" % (m.group(1), m.group(3)),
                    "Another process holds the port (often ssh.socket and ssh.service both on Ubuntu 22.10+), or "
                    "SELinux does not allow sshd on that port.", [ev],
                    ["sudo ss -tlnp | grep :%s" % m.group(1),
                     "SELinux: sudo semanage port -a -t ssh_port_t -p tcp %s" % m.group(1)], rank=3)
        m = re.search(r"Server listening on (\S+) port (\d+)", msg)
        if m:
            agg["listening"].append((m.group(1), m.group(2)))
        if re.search(r"past MaxStartups|beginning MaxStartups throttling", msg):
            rep.add("handshake", "error", "srv_maxstartups", "sshd drops new connections (MaxStartups)",
                    "Too many connections are waiting to log in, usually bots guessing passwords, so sshd drops new "
                    "ones before the greeting. Clients see kex_exchange_identification: Connection reset.", [ev],
                    ["Turn off password logins (PasswordAuthentication no) so bots give up faster.",
                     "Ban scanners with fail2ban or sshguard, or allow port 22 only from known addresses.",
                     "Raise the limit carefully, e.g. MaxStartups 30:30:100."], rank=1)
        m = re.search(r"^(\S+) line (\d+): (.+)$", msg)
        if m and re.search(r"Bad configuration option|Unsupported option|not allowed within a Match|missing argument|"
                           r"Deprecated option", m.group(3)):
            rep.add("server", "error" if "Deprecated" not in m.group(3) else "info", "srv_config_line",
                    "sshd_config error at %s line %s" % (m.group(1), m.group(2)), m.group(3), [ev],
                    ["sudo sshd -t shows every error; fix the line and restart sshd. Until then sshd does not "
                     "start or keeps the old settings."], rank=1)
        m = re.search(r"Could not open (?:user '([^']+)' )?authorized keys '([^']+)': (.+)$", msg)
        if m:
            rep.add("auth", "error", "srv_ak_open", "sshd cannot open %s (%s)" % (m.group(2), m.group(3)),
                    "sshd reads authorized_keys as the user, so the user must be able to read the file and enter "
                    "the directories." if "denied" in m.group(3) else
                    "The file is not where sshd looks (AuthorizedKeysFile), or the home directory is different.",
                    [ev], ["sudo chown -R %s: ~%s/.ssh && chmod 700 ~%s/.ssh && chmod 600 %s" % (
                        m.group(1) or "USER", m.group(1) or "USER", m.group(1) or "USER", m.group(2))], rank=1)
        m = re.search(r"bad ownership or modes for chroot directory(?: component)? \"?([^\"]+)\"?", msg)
        if m:
            rep.add("session", "error", "srv_chroot", "sshd refuses the ChrootDirectory %s" % m.group(1),
                    "Every directory in ChrootDirectory must be owned by root and not writable by group or others.",
                    [ev], ["sudo chown root:root %s && sudo chmod 755 %s; give the user a writable subfolder "
                           "inside it." % (m.group(1), m.group(1))], rank=1)
        m = re.search(r"subsystem request for (\S+) by user (\S+) failed, subsystem not found", msg)
        if m:
            rep.add("session", "error", "sftp_subsystem", "sshd has no %s subsystem" % m.group(1), "", [ev],
                    ["Subsystem sftp internal-sftp in sshd_config, then reload sshd."], rank=1)
        m = re.search(r"avc:\s+denied\s+\{ ([^}]+) \} for .*comm=\"sshd\"(?: name=\"([^\"]+)\")?", msg)
        if m:
            name_bind = "name_bind" in m.group(1)
            rep.add("server" if name_bind else "auth", "error", "srv_selinux",
                    "SELinux blocks sshd from %s %s" % (m.group(1).strip(), m.group(2) or ""),
                    "The file or port has the wrong SELinux label, typically after copying ~/.ssh from elsewhere "
                    "or moving home directories.", [ev],
                    (["sudo semanage port -a -t ssh_port_t -p tcp PORT"] if name_bind else
                     ["sudo restorecon -Rv ~USER/.ssh", "For homes outside /home: sudo semanage fcontext -a -e /home "
                      "/srv/home && sudo restorecon -R /srv/home"]), rank=1)
        m = re.search(r"fatal: Access denied for user (\S+) by PAM account configuration", msg)
        if m:
            rep.add("auth", "error", "srv_pam", "PAM refuses the account %s" % m.group(1),
                    "The PAM account step said no: expired account or password, pam_access rules, or /etc/nologin "
                    "present during boot or shutdown.", [ev],
                    ["sudo chage -l %s; check /etc/security/access.conf and /etc/nologin." % m.group(1)], rank=1)
    noise = agg["invalid"] + agg["badpass"]
    total = sum(noise.values())
    if total >= 10:
        top = ", ".join("%s (%d)" % kv for kv in noise.most_common(3))
        rep.add("server", "info", "brute_force", "%d failed logins for wrong users or passwords from %d addresses" % (
            total, len(noise)), "Background noise from scanners, unless one of them is you.",
                ["most: %s" % top],
                ["Turn off password logins, use fail2ban or sshguard, and check your own address is not banned."],
                rank=8)
    return agg


def check_config(st, ctx, rep, clients):
    cfg = st["sshd"]
    if cfg:
        for k, n, mline in cfg["bad_match"]:
            rep.add("server", "error", "sshd_match_directive", "%s is not allowed inside a Match block (line %d)" % (
                k, n), "Everything after a Match line belongs to that block until the next Match. sshd refuses to "
                "start with this directive there.", ["%s: Match at line %d, %s at line %d" % (cfg["src"], mline, k, n)],
                ["Move %s above the first Match line, or end the block with Match all." % k], rank=1, key=k)
        for k, (v1, n1), (v2, n2) in cfg["dups"]:
            if v1 != v2:
                rep.add("config", "warning", "sshd_first_wins", "%s is set twice; sshd uses the first value" % k,
                        "For most keywords sshd keeps the first value it reads, so line %d (%s) is ignored." % (n2, v2),
                        ["%s line %d: %s %s" % (cfg["src"], n1, k, v1), "%s line %d: %s %s" % (cfg["src"], n2, k, v2)],
                        ["Delete one of the lines; check with sudo sshd -T | grep -i %s" % k.lower()], rank=4)
        watch = {"passwordauthentication", "permitrootlogin", "pubkeyauthentication", "kbdinteractiveauthentication",
                 "authorizedkeysfile", "port", "usepam"}
        later = [(k, v, n) for k, v, n in cfg["after_include"] if k.lower() in watch]
        if later and not cfg["effective"]:
            pw_blocked = any("password" not in c["methods"] for c in clients if c["methods"]) and any(
                k.lower() == "passwordauthentication" and v.lower() == "yes" for k, v, _ in later)
            rep.add("config", "warning" if pw_blocked else "info", "sshd_include_first",
                    "Settings after Include can be overridden by the included files",
                    "sshd keeps the first value it reads, and Include %s comes first. If a file there sets the same "
                    "option (cloud images ship 50-cloud-init.conf with PasswordAuthentication no), these lines have "
                    "no effect." % cfg["includes"][0][0],
                    ["%s line %d: %s %s" % (cfg["src"], n, k, v) for k, v, n in later[:5]],
                    ["See the values sshd really uses: sudo sshd -T | grep -iE '%s'" % "|".join(
                        sorted(set(k.lower() for k, _, _ in later))),
                     "Put your settings in a file that sorts first, e.g. /etc/ssh/sshd_config.d/01-local.conf, or "
                     "edit the file that sets them."], rank=3)
        if cfg_get(cfg, "pubkeyauthentication", "yes").lower() == "no":
            rep.add("auth", "error", "sshd_no_pubkey", "Key logins are turned off (PubkeyAuthentication no)", "",
                    ["%s: pubkeyauthentication no" % cfg["src"]], ["Set PubkeyAuthentication yes and reload sshd."],
                    rank=2)
        algs = cfg_get(cfg, "pubkeyacceptedalgorithms") or cfg_get(cfg, "pubkeyacceptedkeytypes")
        if algs and algs[0] not in "+-^" and "ed25519" not in algs and "rsa-sha2" not in algs:
            rep.add("auth", "warning", "sshd_algs", "PubkeyAcceptedAlgorithms leaves out the algorithms current "
                    "clients use", "Only %s is allowed; OpenSSH 8.8+ clients sign RSA keys with rsa-sha2-256/512 and "
                    "skip the key." % algs, ["%s: PubkeyAcceptedAlgorithms %s" % (cfg["src"], algs)],
                    ["Remove the line to get the defaults."], rank=3)
        akf = cfg_get(cfg, "authorizedkeysfile")
        if akf and akf.split() not in (["%h/.ssh/authorized_keys"], [".ssh/authorized_keys"],
                                       [".ssh/authorized_keys", ".ssh/authorized_keys2"]):
            rep.add("auth", "info", "sshd_akfile", "Keys are read from %s" % akf,
                    "sshd only looks in these files (%%h is the home directory, %%u the user name).",
                    ["%s: AuthorizedKeysFile %s" % (cfg["src"], akf)], [], rank=7)
        user = ctx["user"]
        if user:
            prl = (cfg_get(cfg, "permitrootlogin") or "").lower()
            if user == "root" and prl == "no":
                rep.add("auth", "error", "sshd_root", "PermitRootLogin no: root cannot log in",
                        "", ["%s: PermitRootLogin no" % cfg["src"]],
                        ["Log in as a normal user and use sudo, or set PermitRootLogin prohibit-password for key "
                         "logins."], rank=2)
            elif user == "root" and prl in ("prohibit-password", "without-password") and \
                    any(c["tried_password"] and not c["authed"] for c in clients):
                rep.add("auth", "error", "sshd_root", "Root may only log in with a key (PermitRootLogin %s)" % prl,
                        "Password logins for root are refused even when the password is right.",
                        ["%s: PermitRootLogin %s" % (cfg["src"], prl)], ["Use a key, or log in as another user."],
                        rank=2)
            allow = cfg_all(cfg, "allowusers")
            ip = ctx["client_ip"]
            if allow and not any(user_pattern_match(p, user, ip) for p in allow):
                rep.add("auth", "error", "sshd_allowusers", "%s is not in AllowUsers" % user,
                        "When AllowUsers is set, only the users listed can log in.",
                        ["%s: AllowUsers %s" % (cfg["src"], " ".join(allow))],
                        ["Add %s to AllowUsers, then sudo systemctl reload ssh." % user], rank=2)
            deny = [p for p in cfg_all(cfg, "denyusers") if user_pattern_match(p, user, ip)]
            if deny:
                rep.add("auth", "error", "sshd_denyusers", "%s matches DenyUsers (%s)" % (user, deny[0]), "",
                        ["%s: DenyUsers %s" % (cfg["src"], " ".join(cfg_all(cfg, "denyusers")))],
                        ["Remove the entry and reload sshd."], rank=2)
            if cfg_all(cfg, "allowgroups"):
                rep.add("auth", "info", "sshd_allowgroups", "Only members of %s can log in" % " ".join(
                    cfg_all(cfg, "allowgroups")), "", [], ["Check on the server: id %s" % user], rank=7)
        ports = cfg_all(cfg, "port") or ["22"]
        cport = ctx["port"]
        if cport and cport not in ports:
            rep.add("connect", "error", "port_mismatch", "sshd listens on port %s, the client used %s" % (
                ", ".join(ports), cport), "", ["%s: Port %s" % (cfg["src"], " ".join(ports))],
                ["ssh -p %s ..., or Port %s under the Host entry in ~/.ssh/config." % (ports[0], ports[0])], rank=1)
        la = cfg_all(cfg, "listenaddress")
        if la and all(re.match(r"^(?:127\.|::1|\[::1\]|localhost)", a) for a in la) and ctx["ip"] and \
                not re.match(r"^(?:127\.|::1)", ctx["ip"]):
            rep.add("connect", "error", "listen_local", "sshd listens only on localhost",
                    "", ["%s: ListenAddress %s" % (cfg["src"], " ".join(la))],
                    ["Remove ListenAddress or set the server's address, then restart sshd."], rank=2)
    ccfg = st["client_cfg"]
    if ccfg:
        blocks = ccfg["blocks"]
        for i, b in enumerate(blocks):
            for p in b["patterns"]:
                if not b["implicit"] and (":" in p or "@" in p) and not p.startswith("(match"):
                    rep.add("config", "warning", "client_host_pattern", "Host %s will never match" % p,
                            "Host takes names or patterns only; put the user, port and real name on User, Port and "
                            "HostName lines.", ["%s line %d: Host %s" % (ccfg["src"], b["line"], p)], [], rank=4)
            for k, vals in b["opts"].items():
                if k == "hostname" and re.search(r"@|://", vals[0][1]):
                    rep.add("config", "error", "client_hostname", "HostName %s is not a host name" % vals[0][1],
                            "", ["%s line %d" % (ccfg["src"], vals[0][2])], ["Use HostName host and User user."],
                            rank=2)
            if "*" in b["patterns"] and not b["implicit"]:
                for b2 in blocks[i + 1:]:
                    if "*" in b2["patterns"]:
                        continue
                    for k in b["opts"]:
                        if k in b2["opts"] and k not in MULTI and b["opts"][k][0][1] != b2["opts"][k][0][1]:
                            name, v1, n1 = b["opts"][k][0]
                            _, v2, n2 = b2["opts"][k][0]
                            rep.add("config", "warning", "client_first_wins",
                                    "Host * sets %s before Host %s, so %s %s is ignored" % (
                                        name, " ".join(b2["patterns"]), name, v2),
                                    "ssh uses the first value it finds for each option, reading the file top to "
                                    "bottom.", ["%s line %d: %s %s (Host *)" % (ccfg["src"], n1, name, v1),
                                                "%s line %d: %s %s (Host %s)" % (ccfg["src"], n2, name, v2,
                                                                                  " ".join(b2["patterns"]))],
                                    ["Move the Host * block to the end of the file."], rank=3, key=k + str(n2))


def user_pattern_match(p, user, ip):
    u, _, h = p.partition("@")
    if not fnmatch.fnmatchcase(user, u):
        return False
    return not h or not ip or addr_match(h, ip)


def addr_match(pattern, ip):
    try:
        if "/" in pattern:
            return ipaddress.ip_address(ip) in ipaddress.ip_network(pattern, strict=False)
    except ValueError:
        return False
    return fnmatch.fnmatchcase(ip, pattern)


def from_allows(spec, ip):
    ok = False
    for p in spec.split(","):
        p = p.strip()
        neg = p.startswith("!")
        if addr_match(p.lstrip("!"), ip):
            if neg:
                return False
            ok = True
    return ok


def check_keys_and_listing(st, ctx, rep, agg):
    for src, kind, sev, pid, n, text in st["key_problems"]:
        ev = ["%s: %s" % (src, text)]
        if pid == "private_key_pasted":
            rep.add("auth", "error", "private_key_pasted", "A private key is pasted into %s" % src,
                    "Only public keys (.pub) belong in authorized_keys or key lists. Treat this private key as "
                    "exposed.", ev, ["Remove it, create a new key pair (ssh-keygen -t ed25519) and add the new .pub; "
                                     "remove the old public key everywhere it is authorized."], rank=1, key=src)
        elif pid == "rfc4716":
            rep.add("auth", "error", "rfc4716", "%s holds a key in the SSH2/PuTTY format" % src,
                    "OpenSSH needs one line per key: type, base64 data, comment.", ev,
                    ["Convert it: ssh-keygen -i -f key.pub (or PuTTYgen > Conversions > Export OpenSSH key)."],
                    rank=2, key=src)
        elif pid == "wrapped":
            rep.add("auth", "error", "wrapped", "A key in %s is split over several lines" % src,
                    "Each key must be on one line. Pasting into an editor or terminal often wraps it, and sshd "
                    "then cannot read that key.", ev,
                    ["Put the key back on one line, or add it again with ssh-copy-id or: cat key.pub | ssh USER@HOST "
                     "'cat >> ~/.ssh/authorized_keys'"], rank=3, key=src + str(n))
        elif pid == "crlf":
            rep.add("auth", "warning", "crlf", "%s has Windows line endings" % src,
                    "A key line ending in CR can stop sshd reading it, mostly when the line has no comment.", ev,
                    ["sed -i 's/\\r$//' %s (or dos2unix)" % src], rank=4, key=src)
        elif pid == "dsa":
            rep.add("auth", "error", "dsa", "%s has a DSA key" % src,
                    "DSA keys are disabled since OpenSSH 7.0 and removed in OpenSSH 10.", ev,
                    ["Create an Ed25519 key: ssh-keygen -t ed25519"], rank=3, key=src + str(n))
        elif pid == "rsa_small":
            rep.add("auth", sev, "rsa_small", "%s has a short RSA key" % src,
                    "OpenSSH 9.1 and later refuse RSA keys under 1024 bits; under 2048 bits is weak.", ev,
                    ["Create an Ed25519 key: ssh-keygen -t ed25519"], rank=3, key=src + str(n))
        else:
            rep.add("auth", sev, pid, "%s: %s" % (src, text), "Lines sshd cannot read are skipped.", ev,
                    ["Rewrite the line in plain ASCII: options, key type, base64 data, comment."] if pid != "duplicate"
                    else [], rank=4 if sev != "info" else 8, key=src + str(n))
    user = ctx["user"] or next((e["owner"] for e in st["listing"] if entry_role(e["path"]) == "authorized_keys"), "")
    strict = (cfg_get(st["sshd"], "strictmodes", "yes") or "yes").lower() != "no"
    for e in st["listing"]:
        role = entry_role(e["path"])
        path, mode, owner = e["path"], e["mode"], e["owner"]
        ev = ["%s %s:%s %s" % (oct(mode)[2:].rjust(3, "0"), owner, e["group"], path)]
        if role in ("home", "sshdir", "authorized_keys"):
            if user and owner not in (user, "root"):
                rep.add("auth", "error" if strict else "info", "modes_owner", "%s is owned by %s, not %s" % (
                    path, owner, user), "sshd (StrictModes) ignores authorized_keys if the file, ~/.ssh or the home "
                    "directory belongs to another user.", ev, ["sudo chown %s %s" % (user, path)], rank=2, key=path)
            same = [f for f in rep.findings if f["id"] == "srv_modes" and f["title"].endswith(" " + path)]
            if mode & 0o022 and same:
                same[0]["evidence"] += ev
            elif mode & 0o022:
                private_group = (mode & 0o002) == 0 and e["group"] == owner
                rep.add("auth", "warning" if (private_group or not strict) else "error", "modes",
                        "%s is writable by %s" % (path, "others" if mode & 0o002 else "group " + e["group"]),
                        "With StrictModes (the default) sshd ignores the keys when the home directory, ~/.ssh or "
                        "authorized_keys is writable by group or others." + (
                            " Debian and Ubuntu accept a group-writable path when the group is the user's own "
                            "group with no other members." if private_group else ""), ev,
                        ["chmod %s %s" % ({"home": "go-w", "sshdir": "700", "authorized_keys": "600"}[role], path)],
                        rank=2, key=path)
            if owner == "root" and user and user != "root":
                if (role == "authorized_keys" and not mode & 0o004) or (role != "authorized_keys" and
                                                                        not mode & 0o001):
                    rep.add("auth", "error", "modes_unreadable", "%s cannot be read by %s" % (path, user),
                            "sshd reads authorized_keys with the user's rights, so a root-only file or directory "
                            "means no keys.", ev, ["sudo chown %s: %s" % (user, path)], rank=2, key=path)
        elif role == "private_key" and mode & 0o077:
            rep.add("auth", "error", "key_perms", "The private key %s is readable by others" % path,
                    "ssh refuses private keys that group or others can read.", ev, ["chmod 600 %s" % path], rank=2,
                    key=path)
        elif role == "client_config" and mode & 0o022:
            rep.add("config", "error", "config_perms", "%s is writable by others" % path,
                    "ssh refuses a config file others can change.", ev, ["chmod 600 %s" % path], rank=2, key=path)


def short_type(t):
    t = t.replace("-cert-v01@openssh.com", "-CERT").replace("@openssh.com", "")
    for a, b in (("sk-ssh-ed25519", "ED25519-SK"), ("sk-ecdsa-sha2-nistp256", "ECDSA-SK"), ("ssh-ed25519", "ED25519"),
                 ("ssh-rsa", "RSA"), ("ssh-dss", "DSA")):
        t = t.replace(a, b)
    return re.sub(r"^ecdsa-sha2-nistp\d+", "ECDSA", t)


def build_key_table(st, clients, agg):
    keys = OrderedDict()

    def k(fp, t):
        return keys.setdefault(fp, OrderedDict([("fingerprint", fp), ("type", t), ("names", []), ("offered", False),
                                                ("in_authorized_keys", []), ("server", "")]))
    for c in clients:
        for where in ("candidates", "offered", "accepted"):
            for fp, (path, t) in c[where].items():
                e = k(fp, t)
                if path not in e["names"]:
                    e["names"].append(path)
                if where == "offered":
                    e["offered"] = True
                if where == "accepted":
                    e["server"] = "accepted the key"
    for key in st["keys"]:
        if not key["fp"]:
            continue
        e = k(key["fp"], short_type(key["type"]))
        if key["role"] == "authorized":
            e["in_authorized_keys"].append("%s:%d" % (key["src"], key["line"]))
        if key["comment"] and key["comment"] not in e["names"] and not e["names"]:
            e["names"].append(key["comment"])
    for u, ip, t, fp in agg.get("failed_keys", []):
        k(fp, t)["server"] = "refused (Failed publickey)"
    for u, ip, method, fp in agg.get("accepted", []):
        if fp:
            k(fp, "")["server"] = "accepted (logged in)"
    for fp, f, n in agg.get("found_keys", []):
        e = k(fp, "")
        e["server"] = e["server"] or "found at %s:%s" % (f, n)
    return keys


def cross_checks(st, ctx, rep, clients, agg, keys):
    denied = any(re.search(r"Permission denied \(", ln) for c in clients for ln in c["lines"]) or \
        any(u == ctx["user"] for (u, ip) in agg.get("ips_for_user", {}) if not any(
            a[0] == u for a in agg.get("accepted", [])))
    authorized = [x for x in st["keys"] if x["role"] == "authorized" and x["fp"]]
    listed = set(x["fp"] for x in authorized)
    offered = set(fp for c in clients for fp in c["offered"]) or set(fp for c in clients for fp in c["candidates"])
    attempted = offered or set(fp for (_, _, _, fp) in agg.get("failed_keys", []))
    if not attempted:
        attempted = set(x["fp"] for x in st["keys"] if x["role"] == "local" and x["fp"])
    ip = ctx["client_ip"]
    if ip:
        for x in authorized:
            spec = x["options"].get("from")
            if spec and x["fp"] in attempted and not from_allows(spec, ip):
                rep.add("auth", "error", "key_from", "The key on line %d only works from %s" % (x["line"], spec),
                        "Its from= option does not include %s, the address the server sees." % ip,
                        ["%s line %d: from=\"%s\"" % (x["src"], x["line"], spec)],
                        ["Add %s (or its network in CIDR form) to from=\"...\", or remove the option." % ip], rank=2)
    key_errors = rep.ids() & {"rsa_sha1", "key_perms", "key_format", "key_missing", "key_passphrase", "agent_sign"}
    no_keys = not key_errors and any(not c["offered"] and not c["candidates"] and "publickey" in c["methods"] and
                                     not c["authed"] for c in clients)
    if no_keys and denied:
        rep.add("auth", "error", "no_keys", "Your client had no key to offer",
                "None of the default key files exist and the agent is empty, so only other methods were tried.",
                ["looked for: %s" % ", ".join(c for cl in clients for c in cl["missing_ids"][:6])],
                ["Create a key (ssh-keygen -t ed25519) and add its .pub on the server, or point to your key with "
                 "-i or IdentityFile."], rank=3)
    if denied and authorized and attempted:
        if not attempted & listed:
            rep.add("auth", "error", "key_not_authorized", "None of the keys tried is in authorized_keys",
                    "The server only accepts keys listed in the user's authorized_keys. The keys tried and the keys "
                    "listed do not overlap.",
                    ["tried: %s" % ", ".join(sorted(attempted))[:300],
                     "listed: %s" % ", ".join(sorted(listed))[:300]],
                    ["Add your public key for user %s: ssh-copy-id -i ~/.ssh/KEY.pub %s@%s (needs another way in), "
                     "or append the one-line .pub to ~%s/.ssh/authorized_keys on the server." % (
                         ctx["user"] or "USER", ctx["user"] or "USER", ctx["host"] or "HOST", ctx["user"] or "USER"),
                     "Compare fingerprints with ssh-keygen -lf ~/.ssh/KEY.pub and ssh-keygen -lf "
                     "~/.ssh/authorized_keys."], rank=3)
        else:
            other = [f for f in rep.findings if f["stage"] == "auth" and f["severity"] == "error"]
            if not other:
                rep.add("auth", "warning", "key_listed_but_refused", "Your key is in that authorized_keys, but the "
                        "server still refused it", "So the server is not using that file as you think: wrong user "
                        "or server, a different AuthorizedKeysFile, StrictModes rejecting the modes, from= options, "
                        "or SELinux labels.", ["matching: %s" % ", ".join(sorted(attempted & listed))],
                        ["Read the server log for this attempt (sudo journalctl -u ssh -u sshd --since \"10 min "
                         "ago\", or /var/log/auth.log, /var/log/secure).",
                         "Check modes: namei -l ~USER/.ssh/authorized_keys"], rank=6)
    git = ctx["host"] in GIT_443 or ctx["user"] == "git" or ctx["host"].startswith(("git.", "gitlab.", "bitbucket."))
    if denied and git and not [f for f in rep.findings if f["stage"] == "auth" and f["severity"] == "error"]:
        rep.add("auth", "error", "denied", "The Git host accepted none of your keys (Permission denied)",
                "The Git server only accepts keys added to an account (or as a deploy key on one repository). The "
                "key your client offered is not one of them, or your client offered no key.", [],
                ["ssh -vT git@%s shows the keys your client offers and, when one works, the account it belongs "
                 "to." % (ctx["host"] or "HOST"),
                 "Add the public key (.pub, one line) to your account's SSH keys, or to the repository's deploy "
                 "keys for a server or CI job.",
                 "With several keys, use a Host alias per key with IdentityFile and IdentitiesOnly yes in "
                 "~/.ssh/config."], rank=9)
    if denied and not [f for f in rep.findings if f["stage"] == "auth" and f["severity"] in ("error", "warning")]:
        meth = next((c["methods"] for c in clients if c["methods"]), "")
        rep.add("auth", "error", "denied", "The server refused the login (Permission denied)",
                "The output given does not show why. The server log does: it names the reason for every refused "
                "login." + (" The server allows: %s." % meth if meth else ""), [],
                ["Run ssh -vvv USER@HOST to see which keys are offered.",
                 "On the server: sudo journalctl -u ssh -u sshd --since \"10 min ago\" (or /var/log/auth.log, "
                 "/var/log/secure), sudo sshd -T, cat ~USER/.ssh/authorized_keys and namei -l "
                 "~USER/.ssh/authorized_keys; run this script on them too."], rank=9)
    for c in clients:
        if c["methods"] and "password" not in c["methods"] and "keyboard-interactive" not in c["methods"] and \
                not c["authed"] and not c["offered"] and not c["candidates"]:
            rep.add("auth", "info", "password_off", "The server does not accept passwords",
                    "It only allows: %s." % c["methods"], [], ["Log in with a key."], rank=7)


# ---------------------------------------------------------------- driver

def analyse(paths, opts):
    st = load(paths)
    clients = st["client"]
    c0 = clients[0] if clients else None
    ctx = Ctx(host=(c0["host"] if c0 else "") or "", ip=(c0["ip"] if c0 else "") or "",
              port=(c0["port"] if c0 else "") or "", user=opts.user or (c0["user"] if c0 else "") or "",
              client_ip=opts.client_ip or "")
    rep = Report()
    aggs = {"invalid": Counter(), "badpass": Counter(), "accepted": [], "failed_keys": [], "found_keys": [],
            "listening": [], "ips_for_user": Counter(), "users": Counter()}
    for sv in st["server"]:
        a = check_server(sv, st, ctx, Report())
        for k2 in aggs:
            aggs[k2] += a[k2]
    if not ctx["user"] and aggs["users"]:
        ctx["user"] = aggs["users"].most_common(1)[0][0]
    if not ctx["client_ip"] and ctx["user"]:
        ips = [ip for (u, ip), n in aggs["ips_for_user"].most_common() if u == ctx["user"]]
        ctx["client_ip"] = ips[0] if ips else ""
    for c in clients:
        check_client(c, st, ctx, rep)
    for sv in st["server"]:
        check_server(sv, st, ctx, rep)
    check_config(st, ctx, rep, clients)
    check_keys_and_listing(st, ctx, rep, aggs)
    keys = build_key_table(st, clients, aggs)
    cross_checks(st, ctx, rep, clients, aggs, keys)
    if not clients and not st["server"] and not rep.findings and not st["keys"] and not st["listing"] and \
            not st["sshd"] and not st["client_cfg"]:
        raise InputError("Nothing to check.")
    rep.findings.sort(key=lambda f: (SEV[f["severity"]], ORDER.index(f["stage"]), f["rank"]))
    stages = OrderedDict()
    if c0:
        fail = None
        for s in STAGES:
            errs = [f for f in rep.findings if f["stage"] == s and f["severity"] == "error"]
            if errs:
                fail = (s, errs[0])
                break
        reached = c0["markers"]
        for s in STAGES:
            if fail and s == fail[0]:
                stages[s] = "FAILED: " + fail[1]["title"]
            elif fail and list(STAGES).index(s) > list(STAGES).index(fail[0]):
                stages[s] = "not reached"
            elif fail or s in reached or (s == "session" and c0["exit"] is not None):
                warn = [f for f in rep.findings if f["stage"] == s and f["severity"] == "warning"]
                stages[s] = "ok" + ("; warning: " + warn[0]["title"] if warn else "") + stage_note(s, c0, ctx)
            else:
                stages[s] = "not shown in the output"
    errors = [f for f in rep.findings if f["severity"] == "error"]
    warns = [f for f in rep.findings if f["severity"] == "warning"]
    if c0 and any(v.startswith("FAILED") for v in stages.values()):
        s = next(k2 for k2, v in stages.items() if v.startswith("FAILED"))
        verdict = {"resolve": "Stopped at the name lookup: %s.", "connect": "Stopped at the TCP connection: %s.",
                   "handshake": "Stopped at the SSH handshake: %s.", "hostkey": "Stopped at the host key check: %s.",
                   "auth": "Login refused: %s.", "session": "Logged in, then the session failed: %s."}[s] % (
            stages[s][8:])
    elif errors:
        verdict = "%d problem%s found; first: %s." % (len(errors), "" if len(errors) == 1 else "s", errors[0]["title"])
    elif c0 and c0["authed"]:
        verdict = "Connection and login worked (%s%s)." % (c0["authed"], ", exit status %d" % c0["exit"]
                                                          if c0["exit"] is not None else "")
        if warns:
            verdict += " Warning: %s." % warns[0]["title"]
    elif warns:
        verdict = "No blocking problem found; %d warning%s, first: %s." % (len(warns), "" if len(warns) == 1 else "s",
                                                                         warns[0]["title"])
    else:
        verdict = "No problems found in the files given."
    facts = OrderedDict()
    for k2, v in (("client", c0["version"] if c0 else ""), ("server", c0["server_version"] if c0 else ""),
                  ("host", ctx["host"]), ("address", ctx["ip"]), ("port", ctx["port"]), ("user", ctx["user"]),
                  ("client address seen by the server", ctx["client_ip"])):
        if v:
            facts[k2] = v
    out = OrderedDict([("verdict", verdict), ("stages", stages), ("facts", facts), ("files", st["files"]),
                       ("keys", list(keys.values())), ("findings", rep.findings)])
    return out


def stage_note(s, c, ctx):
    if s == "resolve" and c["ip"]:
        return " (%s -> %s)" % (c["host"], c["ip"])
    if s == "connect" and c["port"]:
        return " (port %s)" % c["port"]
    if s == "handshake" and c["server_version"]:
        return " (server %s)" % c["server_version"]
    if s == "auth" and c["authed"]:
        return " (%s as %s)" % (c["authed"], ctx["user"] or "?")
    if s == "session" and c["exit"] is not None:
        return " (exit status %d)" % c["exit"]
    return ""


def to_markdown(r):
    out = ["# SSH connection report", "", "**Verdict:** " + r["verdict"], ""]
    if r["stages"]:
        out += ["| Stage | Result |", "|---|---|"]
        out += ["| %s | %s |" % (LABEL[s], v.replace("|", "/")) for s, v in r["stages"].items()]
        out.append("")
    if r["facts"]:
        out += ["Facts: " + "; ".join("%s %s" % kv for kv in r["facts"].items()) + ".", ""]
    out += ["Files: " + ", ".join("%s (%s)" % (f["file"], f["type"]) for f in r["files"]), ""]
    if r["keys"]:
        out += ["## Keys", "", "| Fingerprint | Type | Name | Offered | In authorized_keys | Server |",
                "|---|---|---|---|---|---|"]
        for k in r["keys"]:
            out.append("| %s | %s | %s | %s | %s | %s |" % (
                k["fingerprint"], k["type"] or "", ", ".join(os.path.basename(n) or n for n in k["names"]) or "",
                "yes" if k["offered"] else "", ", ".join(k["in_authorized_keys"]) or ("no" if any(
                    x["in_authorized_keys"] for x in r["keys"]) else ""), k["server"]))
        out.append("")
    if r["findings"]:
        out += ["## Findings", ""]
        for i, f in enumerate(r["findings"], 1):
            out += ["### %d. [%s, %s] %s" % (i, f["severity"], LABEL[f["stage"]], f["title"]), ""]
            if f["explanation"]:
                out += [f["explanation"], ""]
            out += ["- " + e for e in f["evidence"]]
            if f["fixes"]:
                out += ["", "Fix:", ""]
                for x in f["fixes"]:
                    lines = x.split("\n")
                    out.append("- " + lines[0])
                    out += ["  " + ln if ln else "" for ln in lines[1:]]
            out.append("")
    else:
        out += ["No problems found.", ""]
    return "\n".join(out).rstrip() + "\n"


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Find why an SSH connection or login fails.")
    ap.add_argument("files", nargs="+", help="client output, server log, sshd_config, ~/.ssh/config, "
                                             "authorized_keys, .pub, ssh-add -l, namei -l or ls -la output; prefix "
                                             "with client:, server:, sshd:, config:, authorized:, local: or listing: "
                                             "to force the type")
    ap.add_argument("--user", help="the user you log in as, if the files do not show it")
    ap.add_argument("--client-ip", help="your address as the server sees it, for from= checks")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    return ap.parse_args(argv)


def main(argv=None):
    opts = parse_args(argv)
    try:
        res = analyse(opts.files, opts)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return 2
    for f in res["findings"]:
        f.pop("rank", None)
        f.pop("_key", None)
    if opts.json:
        print(json.dumps(res, indent=2))
    else:
        sys.stdout.write(to_markdown(res))
    return 1 if any(f["severity"] in ("error", "warning") for f in res["findings"]) else 0


if __name__ == "__main__":
    sys.exit(main())
