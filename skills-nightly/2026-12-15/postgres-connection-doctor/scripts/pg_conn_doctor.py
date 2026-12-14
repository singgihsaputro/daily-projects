#!/usr/bin/env python3
"""PostgreSQL Connection Doctor: why an app or psql cannot connect, or runs out of connections.

Reads what you already have - the client error (psql, libpq, JDBC/HikariCP, psycopg, SQLAlchemy, node-postgres,
Prisma, Django, Rails), the server log, pg_hba.conf, postgresql.conf (or SHOW ALL), a pg_stat_activity export and
PgBouncer's log and ini - and reports each cause with the change to make. pg_hba.conf is evaluated the way
PostgreSQL does it (first matching line wins) for every refused connection found in the logs, and for attempts
you describe with --attempt.

Python 3.8+, standard library only, no network calls. It never needs a password.

Exit codes: 0 nothing to fix, 1 problems found, 2 input not recognised.
"""
from __future__ import print_function

import argparse
import csv
import datetime
import io
import ipaddress
import json
import os
import re
import sys
from collections import Counter, OrderedDict

VERSION = "1.0"
SEV = {"error": 0, "warning": 1, "info": 2}


class InputError(Exception):
    pass


# ---------------------------------------------------------------- causes

CAUSES = OrderedDict()


def cause(cid, sev, title, explain, fixes):
    CAUSES[cid] = {"severity": sev, "title": title, "explain": explain, "fixes": fixes}


cause("hba-no-entry", "error", "No pg_hba.conf line allows this connection",
      "PostgreSQL reads pg_hba.conf top to bottom and uses the first line whose type, database, user and address "
      "match. None matched, so the server refused before asking for a password.",
      ["Add a line for this client above any broader reject line, e.g. "
       "`host  <db>  <user>  <client-address>/32  scram-sha-256` (the pg_hba.conf check shows the exact address).",
       "Reload: `SELECT pg_reload_conf();` or `sudo systemctl reload postgresql`; no restart needed.",
       "Check what the server loaded: `SELECT line_number, type, database, user_name, address, auth_method, error "
       "FROM pg_hba_file_rules;` (PostgreSQL 10+)."])
cause("hba-reject", "error", "A pg_hba.conf reject line matched first",
      "The first matching line has the method reject, so lines below it are never reached.",
      ["Move the allowing line above the reject line, or narrow the reject line, then reload."])
cause("auth-password", "error", "Password authentication failed",
      "The pg_hba.conf line asked for a password (scram-sha-256, md5 or password) and the one sent was wrong. "
      "The server's DETAIL line, when logged, says which pg_hba.conf line matched.",
      ["Check the password the app actually uses (environment variable, secret store, ~/.pgpass) and percent-encode "
       "special characters (@ : / # %) when it is inside a connection URL.",
       "Reset it if needed with `\\password app` in psql (keeps it out of the server log) and update the app."])
cause("auth-scram-secret", "error", "Role has an md5 password but pg_hba.conf asks for scram-sha-256",
      "The DETAIL says the user has no valid SCRAM secret: the password was stored as md5 (set while "
      "password_encryption was md5, or carried over from an older server). A scram-sha-256 line cannot verify it.",
      ["Store the password again as SCRAM: `SET password_encryption = 'scram-sha-256';` then `\\password app` "
       "(the app keeps using the same password).",
       "Find other affected roles: `SELECT rolname FROM pg_authid WHERE rolpassword LIKE 'md5%';`",
       "Keep `password_encryption = scram-sha-256` in postgresql.conf (the default since PostgreSQL 14)."])
cause("auth-no-password-set", "error", "Role has no password, or it has expired",
      "The role cannot log in with a password: none was ever set, or VALID UNTIL has passed.",
      ["`\\password app` in psql, and for expiry `ALTER ROLE app VALID UNTIL 'infinity';`"])
cause("role-missing", "error", "Role (user) does not exist",
      "The user name in the connection does not exist on this server. Common after restoring a dump without roles "
      "(pg_dump does not include roles), a typo, wrong case (\"App\" is not app), or a password-guessing bot.",
      ["Create it: `CREATE ROLE app LOGIN;` then `\\password app`, and grant what it needs; or fix the user name.",
       "To copy roles from the old server: `pg_dumpall --roles-only > roles.sql`."])
cause("db-missing", "error", "Database does not exist",
      "The database name in the connection is not on this server (typo, wrong server or environment, not created "
      "yet, or the client defaulted the database name to the user name).",
      ["List databases with `psql -l` and fix the name, or `CREATE DATABASE shop OWNER app;`."])
cause("no-connect-privilege", "error", "Role has no CONNECT privilege on the database",
      "permission denied for database: the login worked, but CONNECT on this database was revoked from PUBLIC and "
      "not granted to this role.",
      ["`GRANT CONNECT ON DATABASE shop TO app;` (and USAGE on the schemas it needs)."])
cause("auth-peer", "error", "Peer authentication failed (local socket)",
      "A `local ... peer` line matched: over the Unix socket the operating-system user must have the same name as "
      "the database role. `psql -U postgres` from your own account fails this way.",
      ["Run as that OS user: `sudo -u postgres psql`.",
       "Or connect over TCP so a host line with a password applies: `psql -h 127.0.0.1 -U app shop`.",
       "Or add a line above it, e.g. `local  shop  app  scram-sha-256` (keep peer for postgres)."])
cause("auth-ident", "error", "Ident authentication failed",
      "A host line with the ident method matched (the default on some RHEL-family packages). Ident asks an ident "
      "server on the client machine, which almost never runs.",
      ["Change the line's method to scram-sha-256 and reload; set the role's password first."])
cause("auth-cert", "error", "Client certificate required",
      "A hostssl line with the cert method (or clientcert=verify-full) matched, and the client sent no valid "
      "certificate whose CN matches the user.",
      ["Give the client sslcert and sslkey signed by the server's ssl_ca_file, or use a password line for it."])
cause("client-no-password", "error", "The client sent no password",
      "The server asked for a password and the client had none: an empty environment variable or secret, or a "
      "~/.pgpass entry that does not match host:port:database:user.",
      ["Set PGPASSWORD or the password in the connection settings, or fix ~/.pgpass (mode 0600, host written "
       "exactly as the client uses it)."])
cause("client-old-scram", "error", "The client library is too old for scram-sha-256",
      "The server asked for SCRAM (authentication type 10). libpq before version 10, PgJDBC before 42.2.0 and "
      "other old drivers cannot do it.",
      ["Upgrade the driver: psycopg2 built with libpq 10+ (or psycopg 3), PgJDBC 42.x, a current node-postgres, "
       "PHP built against libpq 10+.",
       "Only as a stopgap: an md5 line for that role, with its password stored as md5."])
cause("too-many-clients", "error", "max_connections reached",
      "\"sorry, too many clients already\" or \"remaining connection slots are reserved\": every normal connection "
      "slot is taken. Usually app pools that are too large in total (instances x pool size), or connections that "
      "leak or sit idle in transaction.",
      ["Count who holds them: `SELECT usename, application_name, client_addr, state, count(*) FROM "
       "pg_stat_activity GROUP BY 1, 2, 3, 4 ORDER BY 5 DESC;`",
       "Keep the sum of all pool maximums (every instance, worker and cron job) below max_connections minus the "
       "reserved slots; put PgBouncer in front when you need more clients.",
       "Raise max_connections only with care: each connection costs memory, and it needs a restart."])
cause("too-many-role", "error", "Connection limit for a role or database reached",
      "\"too many connections for role\" or \"for database\": a CONNECTION LIMIT on the role or database is reached "
      "before max_connections.",
      ["`SELECT rolname, rolconnlimit FROM pg_roles WHERE rolconnlimit <> -1;` then `ALTER ROLE app CONNECTION "
       "LIMIT 50;` (or `ALTER DATABASE ... CONNECTION LIMIT`), or shrink the pool."])
cause("refused", "error", "Connection refused: nothing listens on that address and port",
      "The TCP connection was refused: the server is not running, listens on another port, or listens only on "
      "localhost (listen_addresses), or a container port is not published.",
      ["On the server: `sudo ss -ltnp | grep postgres` shows the addresses and port it listens on.",
       "For remote clients set `listen_addresses = '*'` (or the server's private IP) and restart, then allow the "
       "client in pg_hba.conf.",
       "In Docker, connect to the service name on the compose network or publish the port; inside a container, "
       "localhost is the container itself."])
cause("unreachable", "error", "Database server not reachable (refused or timed out)",
      "The driver could not open a connection at all (Prisma P1001 and similar). It is either refused (nothing "
      "listening) or dropped by a firewall.",
      ["From the app host: `pg_isready -h <host> -p 5432` or `nc -vz <host> 5432` - \"refused\" means nothing "
       "listens there, no answer means a firewall or wrong address."])
cause("socket-missing", "error", "No server on the local Unix socket",
      "The client used the Unix socket (no host given) and found no socket file: the server is not running on "
      "this machine, or uses another socket directory (/tmp vs /var/run/postgresql).",
      ["`sudo systemctl status postgresql` (or `pg_lsclusters`); start it or read its log.",
       "If the server runs elsewhere (Docker, another host), pass -h <host>; if the directory differs, pass "
       "`-h /tmp`."])
cause("timeout", "error", "Connection timed out",
      "No answer at all: a firewall, security group or network ACL drops the packets, the address is wrong, or the "
      "server is overloaded.",
      ["From the client: `nc -vz <host> 5432` or `pg_isready -h <host> -p 5432`.",
       "Open TCP 5432 from the client's address in the security group / firewall (ufw, firewalld, nftables)."])
cause("dns", "error", "Host name does not resolve",
      "The client cannot turn the host name into an address: a typo, a Docker service name used outside its "
      "compose network, or a private DNS name used from outside the network.",
      ["`getent hosts <name>` on the client; use a compose service name only from containers on that network."])
cause("ssl-unsupported", "error", "Client requires SSL but the server has ssl = off",
      "sslmode=require (or verify-ca / verify-full) needs a server with SSL enabled.",
      ["Enable ssl on the server (ssl = on with ssl_cert_file and ssl_key_file), or use sslmode=prefer on a "
       "trusted private network."])
cause("ssl-verify", "error", "SSL certificate verification failed",
      "With sslmode=verify-ca or verify-full the client must trust the server's CA, and for verify-full the host "
      "name must match the certificate.",
      ["Give the CA file: `sslrootcert=/path/ca.pem` (managed databases publish theirs).",
       "For verify-full, connect with the host name on the certificate, not an IP address."])
cause("server-closed", "warning", "Server closed the connection unexpectedly",
      "An open connection died: the backend crashed or was killed (often the Linux OOM killer), the server "
      "restarted or failed over, or a firewall, NAT or load balancer dropped an idle connection.",
      ["Check the server log at that time for \"terminated by signal\" or a restart.",
       "Validate pooled connections and retire them before the network's idle timeout (HikariCP maxLifetime and "
       "keepaliveTime, SQLAlchemy pool_pre_ping and pool_recycle), and enable TCP keepalives "
       "(keepalives_idle=60 in the connection settings)."])
cause("starting-up", "warning", "Server was starting, shutting down or in recovery",
      "Connections during a restart, crash recovery or failover are refused for a while.",
      ["Retry with backoff in the app, and find out why the server restarted."])
cause("read-only", "error", "Writes sent to a read-only standby",
      "cannot execute ... in a read-only transaction: the app is connected to a replica (wrong host, or the old "
      "primary after a failover), or default_transaction_read_only is on.",
      ["Point writes at the primary (the cluster's writer endpoint); with libpq 14+ a multi-host URL with "
       "target_session_attrs=read-write picks it."])
cause("pool-exhausted", "error", "The application's connection pool ran out",
      "The app waited for a free connection from its own pool and gave up (HikariCP \"Connection is not "
      "available\", SQLAlchemy QueuePool limit, Prisma P2024, node-postgres timeout, Rails ConnectionTimeoutError). "
      "The database may be fine: connections are held too long (slow queries, open transactions, leaks) or the "
      "pool is too small for the load.",
      ["Find long holders: `SELECT pid, now() - xact_start AS xact_age, state, query FROM pg_stat_activity WHERE "
       "xact_start IS NOT NULL ORDER BY xact_age DESC LIMIT 20;`",
       "Close connections and sessions in finally blocks; turn on leak detection (HikariCP "
       "leakDetectionThreshold).",
       "Only then resize: a few connections per database CPU core is usually enough per app."])
cause("idle-in-tx", "warning", "Connections ended for being idle in transaction",
      "idle_in_transaction_session_timeout closed sessions that opened a transaction and then did nothing. The app "
      "starts a transaction and waits on something else (an HTTP call, a queue, user input) before committing.",
      ["Keep transactions short: make remote calls before BEGIN or after COMMIT, and roll back in every error path."])
cause("idle-session", "info", "Idle sessions closed by idle_session_timeout",
      "PostgreSQL 14+ closes sessions idle longer than idle_session_timeout. Pools that keep idle connections longer "
      "then hand out dead connections.",
      ["Make the pool retire idle connections first (HikariCP idleTimeout / maxLifetime below the timeout) or "
       "validate them before use."])
cause("admin-terminated", "info", "Connections ended by an administrator or a shutdown",
      "pg_terminate_backend(), a fast shutdown or a failover ended these sessions.",
      ["Expected during maintenance; the app should reconnect and retry idempotent work."])
cause("client-reset", "info", "Clients disappeared without closing",
      "could not receive data from client / unexpected EOF: the client process died or a network device dropped "
      "the connection. Many of these point to idle timeouts on NAT gateways or load balancers.",
      ["Enable keepalives (tcp_keepalives_idle on the server or keepalives_idle on the client) below the network's "
       "idle timeout."])
cause("startup-packet", "info", "Something connects to the port without speaking PostgreSQL",
      "incomplete startup packet: a TCP health check or a port scanner opened the port and closed it.",
      ["Harmless when it is your own health check; from unknown addresses it means the port is exposed."])
cause("auth-timeout", "warning", "Authentication timed out",
      "The client did not finish logging in within authentication_timeout (slow LDAP/RADIUS, a client waiting for "
      "a password prompt, or an overloaded server).", ["Check the authentication backend and the client."])
cause("pgbouncer-max-client", "error", "PgBouncer: max_client_conn reached",
      "PgBouncer refused clients because max_client_conn clients are already connected to it.",
      ["Raise max_client_conn (and the open-files limit, `ulimit -n`, above max_client_conn plus server "
       "connections), or shrink the apps' pools - with PgBouncer in front they can be small."])
cause("pgbouncer-wait", "error", "PgBouncer: clients waited too long for a server connection",
      "query_wait_timeout: every server connection in the pool was busy. The pool is too small, or transactions "
      "hold server connections too long (session pooling, idle in transaction).",
      ["Use pool_mode = transaction where the app allows it, raise default_pool_size within the server's "
       "max_connections, and shorten transactions."])
cause("pgbouncer-prepared", "error", "Prepared statements break under transaction pooling",
      "prepared statement \"...\" does not exist / already exists: in transaction pooling each transaction can run "
      "on a different server connection, so a statement prepared on one is missing on another.",
      ["PgBouncer 1.21+: set max_prepared_statements (e.g. 200) in [pgbouncer].",
       "Or turn off server-side prepared statements in the driver: PgJDBC prepareThreshold=0, asyncpg "
       "statement_cache_size=0, Prisma pgbouncer=true, Rails prepared_statements: false."])
cause("pgbouncer-auth", "error", "PgBouncer: client login failed",
      "PgBouncer could not log the client in: the user is not in auth_file, auth_query found nothing, or the "
      "password differs from the one PgBouncer has.",
      ["Put the user in userlist.txt with the same SCRAM secret as on the server (copy it from pg_authid), or use "
       "auth_query with an auth_user."])
cause("pgbouncer-server-login", "error", "PgBouncer cannot log in to PostgreSQL",
      "PgBouncer's own connections to the server fail, so every client of that pool waits or errors.",
      ["Read the FATAL after \"server login failed\" and fix it like any other login (pg_hba.conf for PgBouncer's "
       "address, the password in userlist.txt, the dbname in [databases])."])


# ---------------------------------------------------------------- small helpers

def norm_ts(s):
    m = re.search(r"(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})", s or "")
    return "%sT%s" % (m.group(1), m.group(2)) if m else None


def parse_dt(s):
    t = norm_ts(s)
    if not t:
        return None
    try:
        return datetime.datetime.strptime(t, "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None


def parse_interval(s):
    """'00:12:34', '1 day 02:00:00', '3 days', '45.2' (seconds) -> seconds."""
    t = (s or "").strip()
    if not t:
        return None
    total = 0.0
    m = re.search(r"(\d+)\s+days?", t)
    if m:
        total += int(m.group(1)) * 86400
    m = re.search(r"(-?\d+):(\d{2}):(\d{2}(?:\.\d+)?)", t)
    if m:
        total += int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    elif "day" not in t:
        try:
            total += float(t)
        except ValueError:
            return None
    return total


def human_secs(s):
    s = int(s)
    if s >= 86400:
        return "%dd %dh" % (s // 86400, s % 86400 // 3600)
    if s >= 3600:
        return "%dh %dm" % (s // 3600, s % 3600 // 60)
    if s >= 60:
        return "%dm %ds" % (s // 60, s % 60)
    return "%ds" % s


def read(path):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except (IOError, OSError) as e:
        raise InputError("cannot read %s: %s" % (path, e.strerror or e))
    if data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


DOCKER_NET = ipaddress.ip_network("172.16.0.0/12")
PRIVATE_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
                                                  "169.254.0.0/16", "fc00::/7", "fe80::/10")]


def to_ip(addr):
    try:
        ip = ipaddress.ip_address((addr or "").strip("[]").split("%")[0])
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def private_kind(addr):
    """loopback / docker / private / public, or None when it is not an IP address."""
    if addr == "localhost":
        return "loopback"
    ip = to_ip(addr)
    if ip is None or ip.is_unspecified:
        return None
    if ip.is_loopback:
        return "loopback"
    if ip.version == 4 and ip in DOCKER_NET:
        return "docker"
    if any(ip.version == n.version and ip in n for n in PRIVATE_NETS):
        return "private"
    return "public"


# ---------------------------------------------------------------- pg_hba.conf

HBA_TYPES = ("local", "host", "hostssl", "hostnossl", "hostgssenc", "hostnogssenc")
METHODS = ("trust", "reject", "scram-sha-256", "md5", "password", "gss", "sspi", "ident", "peer", "ldap",
           "radius", "cert", "pam", "bsd", "oauth")
DOTTED = re.compile(r"^\d+\.\d+\.\d+\.\d+$")


def hba_tokens(line):
    out, cur, quoted = [], "", False
    for ch in line:
        if ch == '"':
            quoted = not quoted
            cur += ch
        elif ch == "#" and not quoted:
            break
        elif ch.isspace() and not quoted:
            if cur:
                out.append(cur)
                cur = ""
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


def split_list(field):
    return re.findall(r'"[^"]*"|[^,]+', field)


class HbaLine(object):
    def __init__(self, num, text, typ, dbs, users, addr, method, options):
        self.num, self.text, self.type, self.dbs, self.users = num, text, typ, dbs, users
        self.addr, self.method, self.options = addr, method, options
        self.network = None
        if typ == "local":
            self.addr_kind = "none"
        elif addr == "all":
            self.addr_kind = "all"
        elif addr in ("samehost", "samenet"):
            self.addr_kind = addr
        else:
            try:
                self.network = ipaddress.ip_network(addr, strict=False)
                self.addr_kind = "net"
            except ValueError:
                self.addr_kind = "hostname"


def parse_hba(text):
    lines, notes, raw = [], [], text.splitlines()
    i, n = 0, len(raw)
    while i < n:
        num, line = i + 1, raw[i]
        while line.rstrip().endswith("\\") and i + 1 < n:
            i += 1
            line = line.rstrip()[:-1] + " " + raw[i]
        i += 1
        toks = hba_tokens(line)
        if not toks:
            continue
        if toks[0] in ("include", "include_if_exists", "include_dir"):
            notes.append("line %d: `%s` is not followed; give that file too" % (num, " ".join(toks)))
            continue
        typ = toks[0]
        if typ not in HBA_TYPES:
            notes.append("line %d: unknown connection type %r" % (num, typ))
            continue
        try:
            if typ == "local":
                dbs, users, addr, rest = toks[1], toks[2], None, toks[3:]
            else:
                dbs, users, addr, rest = toks[1], toks[2], toks[3], toks[4:]
                if rest and DOTTED.match(rest[0]) and DOTTED.match(addr):
                    mask = rest.pop(0)
                    try:
                        prefix = ipaddress.ip_network("0.0.0.0/%s" % mask).prefixlen
                    except ValueError:
                        prefix = 32
                    addr = "%s/%d" % (addr, prefix)
            method, options = rest[0], rest[1:]
        except IndexError:
            notes.append("line %d: incomplete line `%s`" % (num, line.strip()))
            continue
        if method not in METHODS:
            notes.append("line %d: unknown authentication method %r" % (num, method))
        lines.append(HbaLine(num, " ".join(line.split()), typ, split_list(dbs), split_list(users), addr, method,
                             options))
    return lines, notes


def unq(s):
    return s[1:-1] if len(s) >= 2 and s[0] == '"' and s[-1] == '"' else s


def match_list(items, value, kind, user=None, replication=False):
    """'yes', 'no' or 'maybe' for a database or user column."""
    result = "no"
    for it in items:
        quoted = it.startswith('"')
        v = unq(it)
        if kind == "db" and not quoted:
            if v == "replication":
                if replication:
                    return "yes"
                continue
            if replication:
                continue
            if v == "all":
                return "yes"
            if v == "sameuser":
                if value is None or user is None:
                    result = "maybe"
                elif value == user:
                    return "yes"
                continue
            if v in ("samerole", "samegroup"):
                result = "maybe"
                continue
        elif kind == "db" and replication:
            continue
        if kind == "user" and not quoted:
            if v == "all":
                return "yes"
            if v.startswith("+"):
                if value == v[1:]:
                    return "yes"
                result = "maybe"
                continue
        if v.startswith("@"):
            result = "maybe"
            continue
        if value is None:
            result = "maybe"
            continue
        if v.startswith("/") and not quoted:
            try:
                if re.search(v[1:], value):
                    return "yes"
            except re.error:
                result = "maybe"
            continue
        if v == value:
            return "yes"
    return result


class Attempt(object):
    def __init__(self, conn, user, db, addr=None, ssl=None, replication=False):
        self.conn, self.user, self.db, self.addr = conn, user, db, addr
        self.ssl, self.replication = ssl, replication

    def key(self):
        return (self.conn, self.user, self.db, self.addr, self.ssl, self.replication)

    def label(self):
        if self.conn == "local":
            base = "local socket, user %s, database %s" % (self.user, self.db)
        else:
            base = "TCP from %s, user %s, database %s, %s" % (
                self.addr, self.user, self.db, {True: "SSL", False: "no SSL", None: "SSL unknown"}[self.ssl])
        return base + (" (replication)" if self.replication else "")


def evaluate(hba, att):
    """First matching line, plus earlier lines that might match (depending on what this tool cannot see)."""
    maybes = []
    for h in hba:
        t = h.type
        if att.conn == "local":
            if t != "local":
                continue
        else:
            if t in ("local", "hostgssenc"):
                continue
            if (t == "hostssl" and att.ssl is False) or (t == "hostnossl" and att.ssl is True):
                continue
        verdicts = [match_list(h.dbs, att.db, "db", att.user, att.replication), match_list(h.users, att.user, "user")]
        if att.conn != "local":
            if h.addr_kind == "all":
                verdicts.append("yes")
            elif h.addr_kind == "net":
                ip = to_ip(att.addr)
                if ip is None:
                    verdicts.append("maybe")
                else:
                    verdicts.append("yes" if ip.version == h.network.version and ip in h.network else "no")
            else:
                verdicts.append("maybe")
            if t in ("hostssl", "hostnossl") and att.ssl is None:
                verdicts.append("maybe")
        if "no" in verdicts:
            continue
        if "maybe" in verdicts:
            maybes.append(h)
            continue
        return h, maybes
    return None, maybes


def parse_attempt(spec):
    kv = dict(re.findall(r"(\w+)=(\S+)", spec))
    local = spec.strip().startswith("local") or kv.get("host") in ("local", "[local]")
    ssl = kv.get("ssl")
    if ssl is not None:
        ssl = ssl.lower() in ("on", "true", "1", "yes", "require")
    if not kv.get("user") or (not local and not kv.get("host")):
        raise InputError("--attempt needs user= and host= (or 'local'), e.g. "
                         "'host=10.0.2.15 user=app db=shop ssl=off'")
    return Attempt("local" if local else "host", kv.get("user"), kv.get("db") or kv.get("database"),
                   None if local else kv.get("host"), ssl, kv.get("replication") in ("1", "true", "yes"))


# ---------------------------------------------------------------- report state

class Report(object):
    def __init__(self, opts):
        self.opts = opts
        self.files = []
        self.events = OrderedDict()
        self.findings = []
        self.hba = None
        self.hba_name = None
        self.hba_notes = []
        self.conf = {}
        self.conf_name = None
        self.max_connections = None
        self.attempts = OrderedDict()
        self.matched_lines = {}
        self.activity = None
        self.bouncer = None
        self.listening = []
        self.client_targets = []
        self.password_fail_hosts = Counter()
        self.password_fail_users = Counter()

    def event(self, cid, line, ts=None, user=None, db=None, host=None, detail=None):
        e = self.events.get(cid)
        if e is None:
            e = self.events[cid] = {"count": 0, "users": Counter(), "dbs": Counter(), "hosts": Counter(),
                                    "first": None, "last": None, "samples": [], "details": Counter()}
        e["count"] += 1
        for counter, val in ((e["users"], user), (e["dbs"], db), (e["hosts"], host)):
            if val:
                counter[val] += 1
        if detail:
            e["details"][detail] += 1
        if ts:
            e["first"] = min(e["first"] or ts, ts)
            e["last"] = max(e["last"] or ts, ts)
        sample = line[:260]
        if len(e["samples"]) < 3 and sample not in e["samples"]:
            e["samples"].append(sample)

    def move(self, src, dst, lf, detail, ts):
        e = self.events.get(src)
        if e:
            e["count"] -= 1
            for counter, val in ((e["users"], lf["user"]), (e["dbs"], lf["db"]), (e["hosts"], lf["host"])):
                if val and counter.get(val):
                    counter[val] -= 1
                    if counter[val] <= 0:
                        del counter[val]
            if lf["line"][:260] in e["samples"]:
                e["samples"].remove(lf["line"][:260])
            if e["count"] <= 0:
                del self.events[src]
        self.event(dst, lf["line"], ts, lf["user"], lf["db"], lf["host"], detail)

    def find(self, sev, fid, title, explain, fixes, evidence=None):
        for f in self.findings:
            if f["id"] == fid and f["title"] == title:
                if evidence and evidence not in f["evidence"]:
                    f["evidence"].append(evidence)
                return
        self.findings.append(OrderedDict([("severity", sev), ("id", fid), ("title", title), ("explanation", explain),
                                          ("fixes", fixes), ("evidence", [evidence] if evidence else [])]))

    def attempt(self, att):
        k = att.key()
        if k not in self.attempts:
            self.attempts[k] = {"attempt": att, "count": 0}
        self.attempts[k]["count"] += 1
        return k


# ---------------------------------------------------------------- logs

Q = r'"([^"]*)"'
NO_ENTRY_RE = re.compile(r'no pg_hba\.conf entry for (replication connection from )?host ' + Q +
                         r'(?:, user ' + Q + r')?(?:, database ' + Q + r')?(?:, ([^"\n]*))?')
REJECT_RE = re.compile(r'pg_hba\.conf rejects (replication )?connection for host ' + Q + r', user ' + Q +
                       r'(?:, database ' + Q + r')?(?:, ([^"\n]*))?')
PW_FAIL_RE = re.compile(r'password authentication failed for user ' + Q)
MATCHED_RE = re.compile(r'Connection matched (?:file "[^"]*" )?(?:pg_hba\.conf )?line (\d+): "(.*)"')
PID_RE = re.compile(r'\[(\d+)(?:-\d+)?\]')
CONN_RECEIVED_RE = re.compile(r'connection received: host=(\S+?)(?:\s+port=\d+|$)')
LISTEN_RE = re.compile(r'listening on IPv[46] address "([^"]+)", port (\d+)')
SEVERITY_SPLIT = re.compile(r'\b(?:LOG|FATAL|ERROR|DETAIL|WARNING|PANIC|HINT|STATEMENT):  ')
BOUNCER_RE = re.compile(r'\b[CS]-0x[0-9a-f]+: ([^/\s]+)/([^@\s]+)@\[?([0-9A-Fa-f.:]+?)\]?:(\d+)')
KV_USER_RE = re.compile(r'\buser=([^,\s]+),?\s*db=([^,\s]+)')
KV_HOST_RE = re.compile(r'\b(?:client|host|remote)=(\[local\]|[0-9A-Fa-f.:]+)')
USERDB_RE = re.compile(r'(?<![\w.@-])([A-Za-z0-9_][A-Za-z0-9_.-]*)@([A-Za-z0-9_][A-Za-z0-9_.-]*)(?=\s)')
PREFIX_HOST_RE = re.compile(r'(\[local\]|\d{1,3}(?:\.\d{1,3}){3}(?=\(\d+\))|[0-9a-fA-F]*:[0-9a-fA-F:]+(?=\(\d+\)))')
CLIENT_TARGET_RES = [
    re.compile(r'connection to server at "([^"]+)"(?: \(([^)]+)\))?, port (\d+) failed'),
    re.compile(r'Is the server running on host "([^"]+)"(?: \(([^)]+)\))? and accepting(?:\s+TCP/IP connections on '
               r'port (\d+))?'),
]
CLEAN_RE = re.compile(r'database system is ready to accept connections|connection authorized|disconnection: session '
                      r'time|checkpoint (?:starting|complete)|listening on Unix socket|login attempt: db=|closing '
                      r'because: client close request|\bstats: \d+ xacts|database system was shut down|redo '
                      r'(?:starts|done)|automatic (?:vacuum|analyze)|replication connection authorized')
BOUNCER_LINE = re.compile(r'pooler error:|server login (?:failed|has been failing)|closing because:')

RULES = [
    ("pgbouncer-max-client", re.compile(r'no more connections allowed \(max_client_conn\)')),
    ("pgbouncer-wait", re.compile(r'(?:pooler error|closing because): query_wait_timeout')),
    ("pgbouncer-server-login", re.compile(r'server login (?:failed|has been failing)')),
    ("pgbouncer-auth", re.compile(r'pooler error: (?:no such user|password authentication failed|SASL authentication '
                                  r'failed|auth failed)')),
    ("pgbouncer-prepared", re.compile(r'prepared statement ' + Q + r' (?:does not exist|already exists)')),
    ("too-many-role", re.compile(r'too many connections for (?:role|database) ' + Q)),
    ("too-many-clients", re.compile(r'sorry, too many clients already|remaining connection slots are reserved|'
                                    r'TooManyConnections')),
    ("pool-exhausted", re.compile(r'Connection is not available, request timed out after|QueuePool limit of size|'
                                  r'\bP2024\b|Timed out fetching a new connection from the connection pool|timeout '
                                  r'exceeded when trying to connect|ConnectionAcquireTimeoutError|could not obtain '
                                  r'a connection from the pool|ConnectionTimeoutError|Unable to acquire JDBC '
                                  r'Connection', re.I)),
    ("client-old-scram", re.compile(r'SCRAM authentication requires libpq version 10|authentication type 10 is not '
                                    r'supported|authentication method 10 not supported|unsupported auth(?:entication)? '
                                    r'(?:type|method) 10|SASL authentication is not supported', re.I)),
    ("client-no-password", re.compile(r'fe_sendauth: no password supplied|client password must be a string|no '
                                      r'password supplied')),
    ("auth-password", re.compile(r'\bP1000\b|Authentication failed against database server')),
    ("role-missing", re.compile(r'\brole ' + Q + r' does not exist')),
    ("db-missing", re.compile(r'\bdatabase ' + Q + r' does not exist')),
    ("no-connect-privilege", re.compile(r'permission denied for database ' + Q)),
    ("auth-peer", re.compile(r'Peer authentication failed for user ' + Q)),
    ("auth-ident", re.compile(r'Ident authentication failed for user ' + Q)),
    ("auth-cert", re.compile(r'connection requires a valid client certificate|certificate authentication failed '
                             r'for user')),
    ("ssl-unsupported", re.compile(r'server does not support SSL, but SSL was required')),
    ("ssl-verify", re.compile(r'certificate verify failed|server certificate for "[^"]*" does not match host name|'
                              r'root certificate file "[^"]*" does not exist|self[- ]signed certificate', re.I)),
    ("read-only", re.compile(r'cannot execute [A-Z ]+ in a read-only transaction')),
    ("starting-up", re.compile(r'the database system is (?:starting up|shutting down|in recovery mode|not yet '
                               r'accepting connections|not accepting connections)')),
    ("idle-in-tx", re.compile(r'terminating connection due to idle-in-transaction timeout')),
    ("idle-session", re.compile(r'terminating connection due to idle-session timeout')),
    ("admin-terminated", re.compile(r'terminating connection due to administrator command')),
    ("auth-timeout", re.compile(r'canceling authentication due to timeout')),
    ("socket-missing", re.compile(r'on socket "[^"]+" failed: No such file or directory|could not connect to '
                                  r'server: No such file or directory')),
    ("dns", re.compile(r'could not translate host name|Name or service not known|Temporary failure in name '
                       r'resolution|nodename nor servname provided|\bENOTFOUND\b|\bEAI_AGAIN\b|UnknownHostException',
                       re.I)),
    ("unreachable", re.compile(r'\bP1001\b|Can\'t reach database server')),
    ("refused", re.compile(r'Connection refused|\bECONNREFUSED\b|Connection to \S+ refused', re.I)),
    ("timeout", re.compile(r'Connection timed out|timeout expired|\bETIMEDOUT\b|connect timeout|Operation timed out|'
                           r'SocketTimeoutException: connect timed out', re.I)),
    ("server-closed", re.compile(r'server closed the connection unexpectedly|SSL SYSCALL error: EOF detected|SSL '
                                 r'connection has been closed unexpectedly|Connection terminated unexpectedly|'
                                 r'\bP1017\b|terminating connection because of crash of another server process|'
                                 r'An I/O error occurred while sending to the backend', re.I)),
    ("client-reset", re.compile(r'could not receive data from client: Connection reset by peer|unexpected EOF on '
                                r'client connection')),
    ("startup-packet", re.compile(r'incomplete startup packet|invalid length of startup packet|unsupported frontend '
                                  r'protocol')),
]
HIKARI_RE = re.compile(r'\(total=(\d+), active=(\d+), idle=(\d+), waiting=(\d+)\)')


def ssl_from(rest):
    r = (rest or "").lower()
    if "ssl off" in r or "no encryption" in r or "gss encryption" in r:
        return False
    if "ssl on" in r or "ssl encryption" in r:
        return True
    return None


def clean_name(v):
    return None if not v or v.startswith("[unknown") else v


def prefix_info(line):
    """(user, database, client host) from a log line's prefix, when the prefix holds them."""
    m = BOUNCER_RE.search(line)
    if m:
        return m.group(2), m.group(1), m.group(3)
    parts = SEVERITY_SPLIT.split(line, 1)
    if len(parts) < 2:
        return None, None, None
    pre = parts[0]
    user = db = host = None
    m = KV_USER_RE.search(pre) or USERDB_RE.search(pre)
    if m:
        user, db = clean_name(m.group(1)), clean_name(m.group(2))
    m = KV_HOST_RE.search(pre) or PREFIX_HOST_RE.search(pre)
    if m:
        host = m.group(1)
    return user, db, host


def client_target(line):
    for rx in CLIENT_TARGET_RES:
        m = rx.search(line)
        if m:
            return (m.group(1), m.group(2), m.group(3))
    m = re.search(r'Connection to ([^\s:]+):(\d+) refused', line)
    if m:
        return (m.group(1), None, m.group(2))
    m = re.search(r'(?:ECONNREFUSED|ETIMEDOUT) ([0-9A-Fa-f.:]+):(\d+)', line)
    if m:
        return (m.group(1), m.group(1), m.group(2))
    return None


def handle_log(rep, text):
    pid_host, last_fail = {}, {}
    last_pid = last_cid = None
    found = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        ts = norm_ts(line)
        cont = raw[:1] in (" ", "\t") and not ts
        if cont:
            pid = last_pid
        else:
            pm = PID_RE.search(line[:90])
            pid = pm.group(1) if pm else None
            last_pid = pid
        m = CONN_RECEIVED_RE.search(line)
        if m:
            if pid:
                pid_host[pid] = m.group(1)
            found = True
            continue
        m = LISTEN_RE.search(line)
        if m:
            rep.listening.append((m.group(1), m.group(2)))
            found = True
            continue
        user, db, host = prefix_info(line)
        if not host and pid in pid_host:
            host = pid_host[pid]
        target = client_target(line)
        cid = None
        if not BOUNCER_LINE.search(line):
            cid = handle_auth_line(rep, line, ts, pid, user, db, host, last_fail, last_cid)
        if cid == "detail":
            found = True
            continue
        if cid is None:
            for rid, rx in RULES:
                m = rx.search(line)
                if not m:
                    continue
                cid = rid
                u, d, detail = user, db, None
                if rid in ("role-missing", "auth-peer", "auth-ident"):
                    u = m.group(1)
                elif rid in ("db-missing", "no-connect-privilege"):
                    d = m.group(1)
                elif rid == "too-many-role":
                    detail = m.group(0)
                elif rid == "pool-exhausted":
                    hm = HIKARI_RE.search(line)
                    if hm and hm.group(1) == hm.group(2):
                        detail = "pool of %s, all in use" % hm.group(1)
                elif rid == "pgbouncer-server-login" and "server login failed:" in line:
                    detail = line.split("server login failed:", 1)[1].strip()[:160]
                rep.event(rid, line, ts, u, d, host, detail)
                break
        if cid:
            found = True
            last_cid = cid
        elif CLEAN_RE.search(line):
            found = True
        if target:
            rep.client_targets.append(target + (cid or (last_cid if cont else None),))
    return found


def handle_auth_line(rep, line, ts, pid, user, db, host, last_fail, last_cid):
    """pg_hba.conf refusals, password failures and their DETAIL lines. Returns the cause id, 'detail' or None."""
    slot = pid or "-"
    m = NO_ENTRY_RE.search(line)
    if m:
        repl, h, u, d, rest = m.groups()
        local = h == "[local]"
        d = d or ("replication" if repl else None)
        k = rep.attempt(Attempt("local" if local else "host", u, d, None if local else h, ssl_from(rest), bool(repl)))
        rep.event("hba-no-entry", line, ts, u, d, h)
        last_fail[slot] = {"key": k, "cid": "hba-no-entry", "user": u, "db": d, "host": h, "line": line}
        return "hba-no-entry"
    m = REJECT_RE.search(line)
    if m:
        repl, h, u, d, rest = m.groups()
        local = h == "[local]"
        d = d or ("replication" if repl else None)
        k = rep.attempt(Attempt("local" if local else "host", u, d, None if local else h, ssl_from(rest), bool(repl)))
        rep.event("hba-reject", line, ts, u, d, h)
        last_fail[slot] = {"key": k, "cid": "hba-reject", "user": u, "db": d, "host": h, "line": line}
        return "hba-reject"
    m = PW_FAIL_RE.search(line)
    if m:
        u = m.group(1)
        rep.event("auth-password", line, ts, u, db, host)
        rep.password_fail_users[u] += 1
        key = None
        if host and host != "[local]":
            rep.password_fail_hosts[host] += 1
            if db and private_kind(host) != "public":
                key = rep.attempt(Attempt("host", u, db, host, None, False))
        last_fail[slot] = {"key": key, "cid": "auth-password", "user": u, "db": db, "host": host, "line": line}
        return "auth-password"
    mm = MATCHED_RE.search(line)
    if "DETAIL:" in line or mm:
        lf = last_fail.get(slot)
        cur = lf["cid"] if lf else last_cid
        if mm:
            if lf and lf["key"] is not None:
                rep.matched_lines[lf["key"]] = (int(mm.group(1)), mm.group(2))
            if cur in rep.events:
                rep.events[cur]["details"]["matched pg_hba.conf line %s: %s" % (
                    mm.group(1), " ".join(mm.group(2).split()))] += 1
        new = None
        if "does not have a valid SCRAM secret" in line:
            new = "auth-scram-secret"
        elif re.search(r'has no password assigned|has an expired password|password has expired', line):
            new = "auth-no-password-set"
        elif re.search(r'Role "[^"]*" does not exist', line):
            new = "role-missing"
        if new and lf and lf["cid"] == "auth-password":
            rep.move("auth-password", new, lf, line.split("DETAIL:", 1)[-1].strip(), ts)
            lf["cid"] = new
        elif "Password does not match" in line and cur in rep.events:
            rep.events[cur]["details"]["password does not match (wrong password)"] += 1
        return "detail"
    return None


# ---------------------------------------------------------------- other inputs

CONF_KEYS = ("listen_addresses", "port", "max_connections", "superuser_reserved_connections",
             "reserved_connections", "password_encryption", "ssl", "idle_in_transaction_session_timeout",
             "idle_session_timeout", "tcp_keepalives_idle", "unix_socket_directories", "authentication_timeout",
             "log_connections", "hba_file")
CONF_LINE = re.compile(r"^\s*(%s)\s*(?:=|\||\s+')" % "|".join(CONF_KEYS))


def parse_conf(text):
    conf = {}
    for raw in text.splitlines():
        if re.match(r"^\s*\w+\s*\|", raw):
            m = re.match(r"^\s*(\w+)\s*\|\s*([^|]*?)\s*(?:\||$)", raw)
        else:
            line = raw.split("#", 1)[0].strip()
            m = re.match(r"^(\w+)\s*(?:=\s*|\s+)(.+?)\s*$", line) if line else None
        if not m:
            continue
        key, val = m.group(1).lower(), m.group(2).strip().strip("'\"")
        if key in CONF_KEYS:
            conf[key] = val
    return conf


def parse_bouncer(text):
    sections, cur = {}, None
    for raw in text.splitlines():
        line = raw.split(";", 1)[0].split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^\[(\w+)\]$", line)
        if m:
            cur = m.group(1).lower()
            sections.setdefault(cur, OrderedDict())
            continue
        if cur and "=" in line:
            k, v = line.split("=", 1)
            sections[cur][k.strip()] = v.strip()
    return sections


def parse_activity(text, name):
    lines = [l for l in text.splitlines() if l.strip()]
    if any(re.match(r"^-+\+-", l.strip()) for l in lines[:5]):
        head = [c.strip() for c in lines[0].split("|")]
        rows = []
        for l in lines[1:]:
            s = l.strip()
            if re.match(r"^-+\+", s) or re.match(r"^\(\d+ rows?\)$", s):
                continue
            cells = [c.strip() for c in l.split("|")]
            if len(cells) >= len(head) - 1:
                rows.append(dict(zip(head, cells + [""] * (len(head) - len(cells)))))
    else:
        delim = "\t" if "\t" in lines[0] and "," not in lines[0] else ","
        reader = csv.DictReader(io.StringIO(text), delimiter=delim)
        rows = [dict((k.strip(), (v or "").strip()) for k, v in r.items() if k and not isinstance(v, list))
                for r in reader]
    if not rows or "state" not in rows[0]:
        raise InputError("%s: a pg_stat_activity export needs a state column" % name)
    return rows


def detect(text):
    lines = [l for l in text.splitlines() if l.strip() and not l.strip().startswith("#")]
    if not lines:
        return None
    rules = [l for l in lines if not re.match(r"^\s*include", l)]
    hba_like = sum(1 for l in rules if re.match(r"^\s*(?:local|host|hostssl|hostnossl|hostgssenc|hostnogssenc)\s+\S+"
                                                r"\s+\S+", l))
    if hba_like and hba_like >= len(rules) * 0.6:
        return "hba"
    if re.search(r"^\s*\[pgbouncer\]\s*$", text, re.M):
        return "pgbouncer"
    first = lines[0].lower()
    if re.search(r"\bstate\b", first) and re.search(r"\b(?:pid|usename|datname|application_name)\b", first):
        return "activity"
    conf_hits = sum(1 for l in lines if CONF_LINE.match(l))
    if conf_hits >= 2 or (conf_hits and conf_hits >= len(lines) * 0.5):
        return "conf"
    return "log"


# ---------------------------------------------------------------- analysis

def guess_net(addr):
    ip = to_ip(addr)
    if ip is None or ip.version != 4:
        return "%s/128" % addr
    return str(ipaddress.ip_network("%s/16" % ip, strict=False))


def analyse_hba(rep):
    rows = []
    if not rep.hba:
        return rows
    for k, a in rep.attempts.items():
        att = a["attempt"]
        line, maybes = evaluate(rep.hba, att)
        row = OrderedDict([("connection", att.label()), ("seen", a["count"]),
                           ("first_match", line.num if line else None), ("rule", line.text if line else None),
                           ("method", line.method if line else None), ("uncertain_lines", [x.num for x in maybes])])
        if line is None:
            row["verdict"] = "refused: no line matches"
        elif line.method == "reject":
            row["verdict"] = "refused by reject line %d" % line.num
        elif line.method == "trust":
            row["verdict"] = "allowed without a password (trust)"
        else:
            row["verdict"] = "allowed if %s succeeds" % line.method
        server = rep.matched_lines.get(k)
        if server and (line is None or server[0] != line.num):
            row["note"] = ("the server reported line %d; the file given is not what the server loaded (check "
                           "`SHOW hba_file`, or reload after editing)" % server[0])
        rows.append(row)
        explain_attempt(rep, att, line, maybes)
    return rows


def explain_attempt(rep, att, line, maybes):
    label = att.label()
    if line is None and att.conn == "host":
        same = [h for h in rep.hba if h.type != "local" and h.method != "reject"
                and match_list(h.dbs, att.db, "db", att.user, att.replication) != "no"
                and match_list(h.users, att.user, "user") != "no"]
        kind = private_kind(att.addr)
        ip = to_ip(att.addr)
        if ip is not None and ip.version == 6 and ip.is_loopback and any(
                h.network is not None and h.network.version == 4 and
                h.network.overlaps(ipaddress.ip_network("127.0.0.0/8")) for h in same):
            rep.find("error", "hba-ipv6-localhost", "localhost resolved to IPv6 ::1, but pg_hba.conf only allows "
                     "127.0.0.1",
                     "The client connected to \"localhost\", which resolved to ::1. An IPv4 line never matches an IPv6 "
                     "connection.",
                     ["Add `host  %s  %s  ::1/128  scram-sha-256` next to the 127.0.0.1/32 line and reload, or connect "
                      "to 127.0.0.1 instead of localhost." % (att.db or "all", att.user or "all")], label)
        elif att.ssl is False and any(h.type == "hostssl" for h in same):
            rep.find("error", "hba-ssl-only", "Only hostssl lines allow user %s, and the client did not use SSL"
                     % att.user,
                     "hostssl lines match SSL connections only; this client connected without SSL (sslmode=disable, "
                     "or the server has ssl = off).",
                     ["Connect with sslmode=require (and make sure ssl = on), or add a host line if plain connections "
                      "are acceptable on that network."], label)
        elif kind == "docker" and same:
            nets = ", ".join(sorted(set(str(h.network) for h in same if h.network is not None))) or "other addresses"
            rep.find("error", "hba-docker", "Client %s (likely a Docker container) is not covered by pg_hba.conf"
                     % att.addr,
                     "%s is in 172.16.0.0/12, where Docker puts its networks. For user %s and database %s, pg_hba.conf "
                     "only allows %s." % (att.addr, att.user, att.db, nets),
                     ["Allow the container network, e.g. `host  %s  %s  %s  scram-sha-256` (check the subnet with "
                      "`docker network inspect <network>`), then reload." % (att.db or "all", att.user or "all",
                                                                           guess_net(att.addr)),
                      "If it is not Docker (the AWS default VPC is also 172.31.0.0/16), allow that subnet instead."],
                     label)
    if maybes:
        nums = ", ".join(str(x.num) for x in maybes)
        rep.find("info", "hba-uncertain", "pg_hba.conf lines that may match, depending on things this tool cannot see",
                 "Lines %s use group membership (+role), @files, samerole, samehost/samenet, host names or an unknown "
                 "SSL state, so they depend on role membership, DNS or the client on the server side." % nums,
                 ["Check them on the server: `SELECT * FROM pg_hba_file_rules WHERE line_number IN (%s);`" % nums],
                 label)


def covers_type(a, b):
    return a == b or (a == "host" and b in ("hostssl", "hostnossl", "hostgssenc", "hostnogssenc"))


def analyse_hba_file(rep):
    if not rep.hba:
        return

    def where(h):
        return "%s line %d" % (rep.hba_name, h.num)

    for i, h in enumerate(rep.hba):
        world = h.type != "local" and (h.addr_kind == "all" or (h.network is not None and h.network.prefixlen == 0))
        loop = h.network is not None and h.network.network_address.is_loopback
        if h.method == "trust" and world:
            rep.find("error", "hba-trust-open", "Line %d trusts every address: anyone who reaches the port logs in "
                     "without a password" % h.num, "`%s`" % h.text,
                     ["Replace trust with scram-sha-256 and limit the address to your application servers."], where(h))
        elif h.method == "trust" and h.type != "local" and not loop:
            rep.find("warning", "hba-trust", "Line %d lets %s log in without a password (trust)" % (h.num, h.addr),
                     "`%s`" % h.text, ["Use scram-sha-256 unless this network is fully trusted."], where(h))
        if h.method == "password" and h.type != "local":
            rep.find("warning", "hba-plain-password", "Line %d sends passwords in clear text (method password)" % h.num,
                     "`%s`" % h.text, ["Use scram-sha-256."], where(h))
        if world and h.method not in ("reject", "trust", "cert"):
            rep.find("info", "hba-open-world", "Line %d accepts password logins from any address" % h.num,
                     "With listen_addresses = '*' and an open firewall, the database is reachable from the internet "
                     "and will get password-guessing attempts.",
                     ["Limit the address to your application servers' network, and keep port 5432 closed to the "
                      "internet."], where(h))
        if h.method == "reject" and h.type != "local" and "all" in h.users and "all" in h.dbs and \
                h.addr_kind in ("all", "net"):
            hidden = [x for x in rep.hba[i + 1:] if x.method != "reject" and x.type != "local"
                      and covers_type(h.type, x.type) and x.dbs != ["replication"]
                      and (h.addr_kind == "all" or (x.network is not None and x.network.version == h.network.version
                                                    and x.network.subnet_of(h.network)))]
            if hidden:
                rep.find("error", "hba-shadowed", "Reject line %d hides the lines below it" % h.num,
                         "Lines %s come after `%s` and cover the same addresses, so PostgreSQL never reaches them."
                         % (", ".join(str(x.num) for x in hidden), h.text),
                         ["Move those lines above line %d, then reload." % h.num], where(h))
    for note in rep.hba_notes:
        rep.find("info", "hba-note", "pg_hba.conf: " + note, "", [], rep.hba_name)
    scram = [h for h in rep.hba if h.method == "scram-sha-256"]
    pe = (rep.conf.get("password_encryption") or "").lower()
    if scram and pe == "md5":
        rep.find("error", "password-encryption-md5", "password_encryption = md5, but pg_hba.conf asks for "
                 "scram-sha-256",
                 "Every password set from now on is stored as md5, and the scram-sha-256 lines (%s) cannot check it: "
                 "those users get \"password authentication failed\" with a correct password."
                 % ", ".join(str(h.num) for h in scram[:8]),
                 ["Set `password_encryption = scram-sha-256`, reload, and set the affected passwords again."],
                 rep.conf_name)
    ssl = (rep.conf.get("ssl") or "").lower()
    if ssl in ("off", "false", "0") and any(h.type == "hostssl" for h in rep.hba):
        rep.find("error", "hostssl-no-ssl", "hostssl lines exist but ssl = off",
                 "With SSL off on the server no connection can match a hostssl line.",
                 ["Turn ssl on (with a certificate) or change those lines to host."], rep.conf_name)


def analyse_network(rep):
    c = rep.conf
    la = c.get("listen_addresses")
    loopback_only, source = False, None
    if la is not None:
        addrs = [a.strip() for a in la.split(",") if a.strip()]
        loopback_only = all(private_kind(a) == "loopback" for a in addrs)
        source = "%s: listen_addresses = '%s'" % (rep.conf_name, la)
    elif rep.listening:
        loopback_only = all(private_kind(a) == "loopback" for a, _ in rep.listening)
        source = "server log: listening on %s" % ", ".join("%s port %s" % x for x in rep.listening)
    failed = [t for t in rep.client_targets if t[3] in ("refused", "unreachable", "timeout")]
    remote = [t for t in failed if private_kind(t[1] or t[0]) != "loopback" and t[0] != "localhost"]
    if loopback_only and source:
        seen = ""
        if remote:
            seen = "; clients were refused at %s" % ", ".join(
                "%s%s port %s" % (t[0], " (%s)" % t[1] if t[1] and t[1] != t[0] else "", t[2] or "?")
                for t in remote[:3])
        rep.find("error" if remote else "info", "listen-localhost", "PostgreSQL listens on localhost only",
                 "Clients on other machines or containers cannot connect at all (Connection refused)%s." % seen,
                 ["Set `listen_addresses = '*'` (or the server's private IP) in postgresql.conf and restart, then "
                  "allow only the clients you want in pg_hba.conf and the firewall."], source)
    port = c.get("port") or (rep.listening[0][1] if rep.listening else None)
    bport = rep.bouncer.get("pgbouncer", {}).get("listen_port") if rep.bouncer else None
    wrong = [t for t in failed if t[2] and port and t[2] != port and t[2] != bport]
    if wrong:
        rep.find("error", "port-mismatch", "Clients connect to port %s but the server listens on %s" % (wrong[0][2], port),
                 "The connection was refused because nothing listens on port %s." % wrong[0][2],
                 ["Use port %s in the connection settings (or change `port` and restart)." % port],
                 rep.conf_name or "server log")
    try:
        rep.max_connections = int(c["max_connections"])
    except (KeyError, ValueError):
        rep.max_connections = rep.opts.max_connections


def reserved_slots(rep):
    try:
        return int(rep.conf.get("superuser_reserved_connections", 3)) + int(rep.conf.get("reserved_connections", 0))
    except ValueError:
        return 3


def analyse_activity(rep):
    rows = rep.activity
    if rows is None:
        return None
    clients = [r for r in rows if (r.get("backend_type") or "client backend") == "client backend"]
    total = len(clients)
    states = Counter((r.get("state") or "(no state)") for r in clients)
    by = Counter((r.get("usename") or "", r.get("application_name") or "", r.get("client_addr") or "",
                  r.get("state") or "") for r in clients)
    now = None
    for r in rows:
        for col in ("now", "query_start", "state_change", "backend_start", "xact_start"):
            d = parse_dt(r.get(col))
            if d and (now is None or d > now):
                now = d
    idle_tx = []
    for r in clients:
        if not (r.get("state") or "").startswith("idle in transaction"):
            continue
        age = None
        for col in ("xact_age", "state_age", "idle_for", "age"):
            if r.get(col):
                age = parse_interval(r.get(col))
                break
        if age is None and now:
            d = parse_dt(r.get("xact_start")) or parse_dt(r.get("state_change"))
            if d:
                age = (now - d).total_seconds()
        idle_tx.append((age or 0, r))
    idle_tx.sort(key=lambda x: -x[0])
    mx = rep.max_connections
    out = OrderedDict([("connections", total), ("by_state", OrderedDict(states.most_common())),
                       ("max_connections", mx), ("usable_slots", None),
                       ("top_holders", [OrderedDict([("user", k[0]), ("application", k[1]), ("client", k[2]),
                                                     ("state", k[3]), ("count", n)]) for k, n in by.most_common(8)])])
    if mx:
        usable = mx - reserved_slots(rep)
        out["usable_slots"] = usable
        pct = 100.0 * total / usable if usable > 0 else 100.0
        if pct >= 90:
            rep.find("error" if pct >= 100 else "warning", "near-max",
                     "%d of %d usable connection slots in use (%.0f%%)" % (total, usable, pct),
                     "New connections will soon get \"sorry, too many clients already\".",
                     CAUSES["too-many-clients"]["fixes"], "pg_stat_activity")
    idle = states.get("idle", 0)
    if total >= 20 and idle >= total * 0.6:
        top = [(k, n) for k, n in by.most_common() if k[3] == "idle"][:3]
        rep.find("warning", "idle-pools", "%d of %d connections are idle" % (idle, total),
                 "Pools keep connections open that do nothing, and each one counts against max_connections. Biggest "
                 "idle holders: %s." % "; ".join("%s / %s from %s: %d" % (k[0] or "-", k[1] or "-", k[2] or "local", n)
                                                 for k, n in top),
                 ["Lower the pools' maximum and minimum idle sizes (HikariCP maximumPoolSize and minimumIdle, "
                  "SQLAlchemy pool_size and max_overflow, Prisma connection_limit), or put PgBouncer in transaction "
                  "mode in front."], "pg_stat_activity")
    worst = [x for x in idle_tx if x[0] >= rep.opts.idle_tx_minutes * 60]
    if worst:
        age, r = worst[0]
        to = rep.conf.get("idle_in_transaction_session_timeout")
        tnote = ""
        if to is not None:
            tnote = " idle_in_transaction_session_timeout is %s." % ("0 (off)" if to in ("0", "0s", "0ms") else to)
        rep.find("warning", "idle-in-tx-open", "%d session(s) idle in transaction for over %d minutes"
                 % (len(worst), rep.opts.idle_tx_minutes),
                 "They hold a connection and their locks, and keep vacuum from cleaning up. The oldest: %s, user %s, "
                 "application %s, from %s.%s" % (human_secs(age), r.get("usename") or "-",
                                                 r.get("application_name") or "-", r.get("client_addr") or "local",
                                                 tnote),
                 ["Find the code path that opens a transaction and then waits; commit or roll back in a finally "
                  "block.",
                  "Add a safety net: `ALTER DATABASE %s SET idle_in_transaction_session_timeout = '5min';`"
                  % (r.get("datname") or "<db>"),
                  "End one now if needed: `SELECT pg_terminate_backend(<pid>);`"], "pg_stat_activity")
    out["idle_in_transaction"] = [OrderedDict([("pid", r.get("pid")), ("user", r.get("usename")),
                                               ("application", r.get("application_name")),
                                               ("age", human_secs(a) if a else None)]) for a, r in idle_tx[:5]]
    return out


def analyse_bouncer(rep):
    b = rep.bouncer
    if not b:
        return
    pg = b.get("pgbouncer", {})
    mode = pg.get("pool_mode", "session")
    mps = pg.get("max_prepared_statements", "0")
    if mode == "transaction" and mps in ("0", ""):
        if "pgbouncer-prepared" in rep.events:
            rep.find("error", "bouncer-prepared-config", "pool_mode = transaction without max_prepared_statements",
                     "This is why the prepared statement errors happen.", CAUSES["pgbouncer-prepared"]["fixes"],
                     "pgbouncer.ini")
        else:
            rep.find("info", "bouncer-prepared-note", "Transaction pooling without max_prepared_statements",
                     "Drivers that use server-side prepared statements (PgJDBC after 5 executions, asyncpg, Prisma) "
                     "fail now and then in transaction mode.", CAUSES["pgbouncer-prepared"]["fixes"], "pgbouncer.ini")
    if "pgbouncer-max-client" in rep.events and pg.get("max_client_conn"):
        rep.events["pgbouncer-max-client"]["details"]["max_client_conn = %s" % pg["max_client_conn"]] += 1
    try:
        pool = int(pg.get("default_pool_size", "20"))
        cap = int(pg.get("max_db_connections", "0") or 0)
    except ValueError:
        return
    dbs = [d for d in b.get("databases", {}) if d != "*"] or list(b.get("databases", {}))
    mx = rep.max_connections
    if mx and dbs and not cap:
        total = pool * len(dbs)
        usable = mx - reserved_slots(rep)
        if total > usable:
            rep.find("warning", "bouncer-pool-size", "PgBouncer can open more server connections than the server "
                     "allows",
                     "default_pool_size %d x %d database entr%s = %d server connections per user, while max_connections "
                     "leaves %d usable slots." % (pool, len(dbs), "y" if len(dbs) == 1 else "ies", total, usable),
                     ["Set max_db_connections (and max_user_connections) in [pgbouncer] below the usable slots, or "
                      "lower default_pool_size."], "pgbouncer.ini")


def analyse_exposure(rep):
    public = [h for h in rep.password_fail_hosts if private_kind(h) == "public"]
    tries = sum(rep.password_fail_hosts[h] for h in public)
    if len(public) >= 3 or tries >= 20:
        users = ", ".join("%s (%d)" % kv for kv in rep.password_fail_users.most_common(4))
        rep.find("error", "exposed", "Password guessing from %d internet address(es)" % len(public),
                 "%d failed logins come from public addresses (%s%s), trying users %s. The database port is open to "
                 "the internet." % (tries, ", ".join(public[:5]), ", ..." if len(public) > 5 else "", users),
                 ["Close port 5432 to the internet (firewall or security group) and reach the database over a private "
                  "network, VPN or SSH tunnel.",
                  "Limit pg_hba.conf host lines to your application servers; avoid 0.0.0.0/0.",
                  "Make sure the postgres role has a long random password, or cannot log in over the network."])


def build(rep):
    analyse_network(rep)
    hba_rows = analyse_hba(rep)
    analyse_hba_file(rep)
    activity = analyse_activity(rep)
    analyse_bouncer(rep)
    analyse_exposure(rep)
    if rep.attempts and not rep.hba:
        rep.find("info", "need-hba", "Add pg_hba.conf to see which line decides each refused connection",
                 "Refused connections were found, but without pg_hba.conf they cannot be checked line by line.",
                 ["On the server: `psql -c 'SHOW hba_file'`, then give that file (it holds no passwords)."])
    events = []
    for cid, e in rep.events.items():
        c = CAUSES[cid]
        events.append(OrderedDict([
            ("id", cid), ("severity", c["severity"]), ("title", c["title"]), ("count", e["count"]),
            ("users", OrderedDict(e["users"].most_common(5))), ("databases", OrderedDict(e["dbs"].most_common(5))),
            ("clients", OrderedDict(e["hosts"].most_common(5))), ("first", e["first"]), ("last", e["last"]),
            ("details", OrderedDict(e["details"].most_common(4))), ("explanation", c["explain"]),
            ("fixes", c["fixes"]), ("samples", e["samples"])]))
    events.sort(key=lambda x: (SEV[x["severity"]], -x["count"]))
    finds = sorted(rep.findings, key=lambda f: SEV[f["severity"]])
    n_err = sum(1 for x in events + finds if x["severity"] == "error")
    n_warn = sum(1 for x in events + finds if x["severity"] == "warning")
    refused = sum(1 for h in hba_rows if h["verdict"].startswith("refused"))
    if n_err:
        first = next(x for x in events + finds if x["severity"] == "error")
        verdict = "%d problem(s) stop or break connections. Start with: %s." % (n_err, first["title"])
    elif refused:
        verdict = "pg_hba.conf refuses %d of the connections checked." % refused
    elif n_warn:
        verdict = "Connections work, but %d warning(s) explain dropped, slow or wasted connections." % n_warn
    else:
        verdict = "No connection problem found in the files given."
    return OrderedDict([("tool", "postgres-connection-doctor"), ("version", VERSION), ("files", rep.files),
                        ("verdict", verdict), ("errors", events), ("hba_check", hba_rows), ("activity", activity),
                        ("findings", finds)])


def analyse(paths, opts):
    rep = Report(opts)
    for p in paths:
        text = read(p)
        name = os.path.basename(p)
        kind = detect(text)
        if kind == "hba":
            rep.hba, rep.hba_notes = parse_hba(text)
            rep.hba_name = name
        elif kind == "pgbouncer":
            rep.bouncer = parse_bouncer(text)
        elif kind == "activity":
            rep.activity = parse_activity(text, name)
        elif kind == "conf":
            rep.conf.update(parse_conf(text))
            rep.conf_name = name
        elif kind is None or not handle_log(rep, text):
            raise InputError("%s: not recognised. Give a PostgreSQL server or client log, a driver error, pg_hba.conf, "
                             "postgresql.conf or SHOW ALL output, a pg_stat_activity export, or PgBouncer's log or ini."
                             % p)
        rep.files.append(OrderedDict([("file", name), ("read_as", kind)]))
    for spec in opts.attempt or []:
        rep.attempt(parse_attempt(spec))
    return build(rep)


# ---------------------------------------------------------------- output

def to_markdown(r):
    out = ["# PostgreSQL Connection Doctor", "", "**Verdict:** " + r["verdict"], ""]
    if r["files"]:
        out += ["Files: " + ", ".join("%s (%s)" % (f["file"], f["read_as"]) for f in r["files"]), ""]
    if r["errors"]:
        out += ["## Errors by cause", "", "| Severity | Cause | Lines | Users | Databases | Clients |",
                "|---|---|---|---|---|---|"]
        for e in r["errors"]:
            out.append("| %s | %s | %d | %s | %s | %s |" % (
                e["severity"], e["title"], e["count"], ", ".join(e["users"]) or "-",
                ", ".join(e["databases"]) or "-", ", ".join(e["clients"]) or "-"))
        out.append("")
    if r["hba_check"]:
        out += ["## pg_hba.conf check (first matching line wins)", "",
                "| Connection | Seen | First matching line | Result |", "|---|---|---|---|"]
        for h in r["hba_check"][:15]:
            line = "%d: `%s`" % (h["first_match"], h["rule"]) if h["first_match"] else "none"
            out.append("| %s | %d | %s | %s |" % (h["connection"], h["seen"], line, h["verdict"]))
        if len(r["hba_check"]) > 15:
            out += ["", "%d more in --json." % (len(r["hba_check"]) - 15)]
        notes = [h for h in r["hba_check"] if h.get("note")]
        if notes:
            out.append("")
            out += ["Note for %s: %s." % (h["connection"], h["note"]) for h in notes]
        out.append("")
    a = r.get("activity")
    if a:
        slots = " of %d usable slots" % a["usable_slots"] if a.get("usable_slots") else ""
        out += ["## Connections now (pg_stat_activity)", "",
                "%d client connections%s. By state: %s." % (a["connections"], slots, ", ".join(
                    "%s %d" % kv for kv in a["by_state"].items())), "",
                "| User | Application | Client | State | Count |", "|---|---|---|---|---|"]
        for t in a["top_holders"]:
            out.append("| %s | %s | %s | %s | %d |" % (t["user"] or "-", t["application"] or "-",
                                                     t["client"] or "local", t["state"] or "-", t["count"]))
        out.append("")
    if r["errors"]:
        out += ["## Causes and fixes", ""]
        for e in r["errors"]:
            out += ["### [%s] %s (%d)" % (e["severity"], e["title"], e["count"]), "", e["explanation"], ""]
            if e["first"]:
                out.append("Seen %s to %s." % (e["first"], e["last"]))
            for d, n in e["details"].items():
                out.append("Detail (%d): %s" % (n, d))
            if e["samples"]:
                out.append("")
                out += ["    " + s for s in e["samples"][:2]]
            out += [""] + ["- " + f for f in e["fixes"]] + [""]
    if r["findings"]:
        out += ["## Configuration and other findings", ""]
        for f in r["findings"]:
            out += ["### [%s] %s" % (f["severity"], f["title"]), ""]
            if f["explanation"]:
                out += [f["explanation"], ""]
            if f["evidence"]:
                out += ["Where: " + "; ".join(f["evidence"]), ""]
            if f["fixes"]:
                out += ["- " + fx for fx in f["fixes"]] + [""]
    return "\n".join(out).rstrip() + "\n"


def parse_args(argv):
    ap = argparse.ArgumentParser(description="Find why PostgreSQL connections fail or run out.")
    ap.add_argument("files", nargs="*", help="client errors, server log, pg_hba.conf, postgresql.conf or SHOW ALL, "
                    "pg_stat_activity export, pgbouncer.ini, PgBouncer log")
    ap.add_argument("--attempt", action="append", metavar="SPEC",
                    help="a connection to check against pg_hba.conf, e.g. 'host=10.0.2.15 user=app db=shop ssl=off' "
                         "or 'local user=postgres db=postgres' (repeatable)")
    ap.add_argument("--max-connections", type=int, help="max_connections when postgresql.conf is not given")
    ap.add_argument("--idle-tx-minutes", type=int, default=5,
                    help="report sessions idle in transaction longer than this (default 5)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    opts = ap.parse_args(argv)
    if not opts.files and not opts.attempt:
        ap.error("give at least one file, or --attempt with pg_hba.conf")
    return opts


def main(argv=None):
    opts = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        res = analyse(opts.files, opts)
    except InputError as e:
        print("pg_conn_doctor: %s" % e, file=sys.stderr)
        return 2
    if opts.json:
        print(json.dumps(res, indent=2))
    else:
        sys.stdout.write(to_markdown(res))
    bad = any(x["severity"] in ("error", "warning") for x in res["errors"] + res["findings"]) or \
        any(h["verdict"].startswith("refused") for h in res["hba_check"])
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
