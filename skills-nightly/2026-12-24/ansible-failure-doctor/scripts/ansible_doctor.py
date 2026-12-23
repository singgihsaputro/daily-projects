#!/usr/bin/env python3
"""Explain why an ansible-playbook run failed, from its output.

Python 3.8+, standard library only. No network calls, nothing is run or changed.
"""
import argparse
import difflib
import gzip
import json
import os
import re
import sys

ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
PREFIXES = [
    # ansible.cfg log_path, older and newer layouts
    re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d,\d+ (?:p=\d+ u=\S+ n=\S+(?: \w+)?\s*\| ?|\d+ \S+ \w+ \| ?)"),
    # GitHub Actions, GitLab, docker logs -t
    re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z (?:\d\d[OE][ +]?)?"),
    # Jenkins timestamper
    re.compile(r"^\[\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z\] ?"),
]
BANNER = re.compile(r"^(PLAY|TASK|RUNNING HANDLER) \[(.*)\]\s*\**\s*$")
RECAP = re.compile(r"^PLAY RECAP \**\s*$")
RECAP_ROW = re.compile(r"^(\S+)\s*:\s*ok=(\d+)\s+changed=(\d+)\s+unreachable=(\d+)\s+failed=(\d+)(.*)$")
RESULT = re.compile(r"^(fatal|failed): \[([^\]]+)\](?::)?\s*(?:\(item=(.*?)\) )?(?::\s*)?(FAILED!|UNREACHABLE!)?\s*=>\s?(.*)$")
STATUS = re.compile(r"^(ok|changed|skipping|included|rescued): (?:\[([^\]]+)\])?")
ORIGIN = re.compile(r"^Origin: (.+?)(?::(\d+))?(?::(\d+))?$")
OLD_ORIGIN = re.compile(r"appears? to (?:be|have been) in '([^']+)': line (\d+), column (\d+)")
SECRET = re.compile(
    r"(?i)(?<!incorrect )((?:--?|\b)[\w-]*(?:password|passwd|passphrase|secret|token|api[_-]?key|access[_-]?key)[\w-]*[\"']?\s*[=:]\s*[\"']?)([^\s\"',;&}]{3,})")
SECRET_QUOTED = re.compile(r"(?i)((?:password|passwd|passphrase|secret|token|api[_-]?key|access[_-]?key)\w*[\"']?\s*[=:]\s*[\"'])[^\"'\n]+([\"'])")
SECRET_FLAG = re.compile(r"(?i)(\s--?[\w-]*(?:password|passwd|passphrase|secret|token|api-?key|access-?key)[\w-]*\s+[\"']?)([^\s\"'-][^\s\"']*)")
URL_CRED = re.compile(r"(\w+://[^\s:/@]*:)([^\s/@]+)@")
MYSQL_P = re.compile(r"(\b(?:mysql|mysqldump|mysqladmin|mariadb)\b[^|;]*?\s-p)(\S+)")

TASK_WORDS = ("when loop register become become_user notify tags vars name args delegate_to run_once until retries "
              "delay ignore_errors changed_when failed_when environment no_log with_items block rescue always "
              "listen async poll check_mode diff any_errors_fatal loop_control").split()

COLLECTIONS = {
    "docker_container": "community.docker", "docker_compose": "community.docker", "docker_compose_v2": "community.docker",
    "docker_image": "community.docker", "docker_network": "community.docker", "docker_volume": "community.docker",
    "docker_login": "community.docker", "ufw": "community.general", "npm": "community.general",
    "timezone": "community.general", "snap": "community.general", "alternatives": "community.general",
    "ini_file": "community.general", "htpasswd": "community.general", "modprobe": "community.general",
    "locale_gen": "community.general", "git_config": "community.general", "composer": "community.general",
    "supervisorctl": "community.general", "gem": "community.general", "homebrew": "community.general",
    "pacman": "community.general", "archive": "community.general", "slack": "community.general",
    "lvol": "community.general", "lvg": "community.general", "filesystem": "community.general",
    "nmcli": "community.general", "pam_limits": "community.general", "terraform": "community.general",
    "openssh_keypair": "community.crypto", "openssl_certificate": "community.crypto",
    "x509_certificate": "community.crypto", "openssl_privatekey": "community.crypto",
    "openssl_csr": "community.crypto", "acme_certificate": "community.crypto",
    "mysql_db": "community.mysql", "mysql_user": "community.mysql", "mysql_query": "community.mysql",
    "postgresql_db": "community.postgresql", "postgresql_user": "community.postgresql",
    "postgresql_privs": "community.postgresql", "postgresql_query": "community.postgresql",
    "postgresql_ext": "community.postgresql", "mongodb_user": "community.mongodb",
    "rabbitmq_user": "community.rabbitmq", "rabbitmq_vhost": "community.rabbitmq",
    "synchronize": "ansible.posix", "firewalld": "ansible.posix", "sysctl": "ansible.posix",
    "seboolean": "ansible.posix", "selinux": "ansible.posix", "mount": "ansible.posix",
    "authorized_key": "ansible.posix", "acl": "ansible.posix", "at": "ansible.posix",
    "k8s": "kubernetes.core", "k8s_info": "kubernetes.core", "helm": "kubernetes.core",
    "ec2_instance": "amazon.aws", "s3_object": "amazon.aws", "ec2_group": "amazon.aws",
    "win_service": "ansible.windows", "win_package": "ansible.windows", "win_copy": "ansible.windows",
    "win_shell": "ansible.windows", "zabbix_host": "community.zabbix", "grafana_dashboard": "community.grafana",
    "proxysql_backend_servers": "community.proxysql", "hashi_vault": "community.hashi_vault",
}


def mask(text):
    text = URL_CRED.sub(r"\1****@", text)
    text = MYSQL_P.sub(r"\1****", text)
    text = SECRET_QUOTED.sub(r"\1****\2", text)
    text = SECRET_FLAG.sub(r"\1****", text)
    return SECRET.sub(r"\1****", text)


# ---------------------------------------------------------------- reading

def clean_lines(text):
    out = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = ANSI.sub("", line).rstrip("\r").lstrip("\ufeff")
        for rx in PREFIXES:
            new = rx.sub("", line, count=1)
            if new != line:
                line = new
                break
        out.append(line)
    return out


def unquote(value):
    value = value.strip()
    if len(value) > 1 and value[0] == value[-1] == "'":
        return value[1:-1].replace("''", "'")
    if len(value) > 1 and value[0] == value[-1] == '"':
        try:
            return json.loads(value)
        except ValueError:
            return value[1:-1]
    return value


def parse_yaml_block(lines):
    """Top-level keys of the indented block the YAML result format prints."""
    body = [l for l in lines if l.strip()]
    if not body:
        return {}
    base = min(len(l) - len(l.lstrip()) for l in body)
    data, key, buf = {}, None, []

    def flush():
        if key is None:
            return
        first = buf[0].strip()
        rest = buf[1:]
        if re.match(r"^[|>][-+]?\d*$", first):
            pad = min([len(l) - len(l.lstrip()) for l in rest if l.strip()] or [0])
            data[key] = "\n".join(l[pad:] for l in rest).strip("\n")
        elif rest and first and first[0] in "'\"":
            data[key] = unquote(" ".join([first] + [l.strip() for l in rest]))
        elif rest and not first:
            items = [l.strip() for l in rest if l.strip()]
            data[key] = [unquote(i[2:]) for i in items] if items and all(i.startswith("- ") for i in items) else "\n".join(items)
        else:
            data[key] = unquote(" ".join([first] + [l.strip() for l in rest]))

    for line in lines:
        m = re.match(r"^ {%d}([A-Za-z_][\w.-]*):(?: (.*))?$" % base, line)
        if m:
            flush()
            key, buf = m.group(1), [m.group(2) or ""]
        elif key is not None:
            buf.append(line)
    flush()
    return data


def read_payload(lines, i, first):
    """Return (result dict, index of the next unread line)."""
    first = first.strip()
    if first.startswith("{"):
        try:
            return json.loads(first), i + 1
        except ValueError:
            pass
        for j in range(i + 1, min(len(lines), i + 5000)):
            if lines[j].startswith("}"):
                try:
                    return json.loads("\n".join([first] + lines[i + 1:j + 1]), strict=False), j + 1
                except ValueError:
                    break
            if BANNER.match(lines[j]) or RESULT.match(lines[j]) or RECAP.match(lines[j]):
                break
        data = {}  # cut or damaged JSON: take the fields that are still readable
        for k in ("msg", "reason", "stderr", "module_stderr", "module_stdout", "stdout"):
            m = re.search(r'"%s": "((?:[^"\\]|\\.)*)' % k, first)
            if m:
                try:
                    data[k] = json.loads('"' + m.group(1).rstrip("\\") + '"')
                except ValueError:
                    data[k] = m.group(1)
        return data or {"msg": first}, i + 1
    j = i + 1
    block = []
    while j < len(lines) and (lines[j].startswith(" ") or (not lines[j].strip() and j + 1 < len(lines) and lines[j + 1].startswith("  "))):
        block.append(lines[j])
        j += 1
    data = parse_yaml_block(block)
    if not data and first:
        data = {"msg": first}
    return data, j


def as_text(value):
    if value is None:
        return ""
    if isinstance(value, (list, tuple)):
        return " ".join(as_text(v) for v in value)
    if isinstance(value, dict):
        return json.dumps(value)
    return str(value)


def new_run():
    return {"plays": [], "failures": [], "errors": [], "recap": {}, "no_hosts": [], "unmatched": [],
            "empty_inventory": False, "retries": 0, "handler_hosts": set(), "last_task": {}, "play_hosts": set(), "tasks": 0}


def parse(text):
    lines = clean_lines(text)
    runs, run = [], new_run()
    play = task = None
    path = None
    pending = None   # the last "[ERROR]: Task failed" block of this task
    in_recap = False
    i = 0

    def used(r):
        return r["plays"] or r["errors"] or r["recap"] or r["failures"]

    while i < len(lines):
        line = lines[i]
        m = BANNER.match(line)
        if m:
            kind, name = m.groups()
            if kind == "PLAY":
                if run["recap"] or in_recap:
                    runs.append(run)
                    keep = run
                    run = new_run()
                    run["empty_inventory"] = False
                    if keep.get("next_unmatched"):
                        run["unmatched"] = keep.pop("next_unmatched")
                in_recap = False
                play = name
                run["plays"].append(name)
                run["play_hosts"] = set()
                task = None
            else:
                task = name
                run["tasks"] += 1
                if kind == "RUNNING HANDLER":
                    task = "handler: " + name
            pending = path = None
            i += 1
            continue
        if RECAP.match(line):
            in_recap = True
            i += 1
            continue
        m = RECAP_ROW.match(line)
        if m and in_recap:
            extra = dict((k, int(v)) for k, v in re.findall(r"(\w+)=(\d+)", m.group(6)))
            run["recap"][m.group(1)] = {
                "ok": int(m.group(2)), "changed": int(m.group(3)), "unreachable": int(m.group(4)),
                "failed": int(m.group(5)), "rescued": extra.get("rescued", 0), "ignored": extra.get("ignored", 0)}
            i += 1
            continue
        m = re.match(r"^task path: (.+?):(\d+)\s*$", line)
        if m:
            path = (m.group(1), int(m.group(2)), None)
            i += 1
            continue
        m = re.match(r"^\s*(?:\[ERROR\]: |ERROR! )(.*)$", line)
        if m:
            block = [m.group(1)]
            origin = also = None
            j = i + 1
            while j < len(lines):
                l = lines[j]
                if (BANNER.match(l) or RESULT.match(l) or RECAP.match(l) or STATUS.match(l)
                        or re.match(r"^\s*(\[ERROR\]: |ERROR! |\[WARNING\]|\[DEPRECATION|Error: |##\[|FAILED - RETRYING|ASYNC )", l)
                        or l.startswith("...ignoring")):
                    break
                o = ORIGIN.match(l)
                if o:
                    place = (o.group(1), int(o.group(2) or 0), int(o.group(3) or 0))
                    if origin is None:
                        origin = place
                    elif place[:2] != origin[:2]:
                        also = place   # the template or variable file the task got the value from
                block.append(l)
                j += 1
            full = "\n".join(block).strip()
            o = OLD_ORIGIN.search(full)
            if o:
                origin = (o.group(1), int(o.group(2)), int(o.group(3)))
            if full.startswith("Task failed"):
                pending = {"text": full, "origin": origin, "also": also}
            else:
                if run["recap"]:
                    runs.append(run)
                    run = new_run()
                    in_recap = False
                    play = task = None
                run["errors"].append({"text": full, "origin": origin, "also": also, "play": play, "task": task})
            i = j
            continue
        m = RESULT.match(line)
        if m:
            word, host, item, state, rest = m.groups()
            data, j = read_payload(lines, i, rest)
            host, _, delegated = host.partition(" -> ")
            run["last_task"][host] = run["tasks"]
            run["play_hosts"].add(host)
            text_msg = as_text(data.get("msg") or data.get("reason"))
            censored = "censored" in data
            err_text = ""
            also = None
            origin = path
            if pending:
                origin = pending["origin"] or path
                also = pending["also"]
                head = text_msg.strip().split("\n")[0].rstrip(".")
                if head and head in pending["text"] and not censored:
                    err_text = re.split(r"\nOrigin: ", pending["text"])[0]
            o = OLD_ORIGIN.search(text_msg)
            if o:
                origin = (o.group(1), int(o.group(2)), int(o.group(3)))
            run["failures"].append({
                "play": play, "task": task or "(unnamed task)", "host": host, "delegated": delegated or None,
                "item": item, "unreachable": state == "UNREACHABLE!" or bool(data.get("unreachable") is True),
                "data": data, "msg": text_msg, "error_text": err_text, "origin": origin, "also": also,
                "censored": censored, "outcome": "stopped", "number": run["tasks"]})
            i = j
            continue
        if line.startswith("...ignoring"):
            # The marker belongs to the last host; loop items of that host in the same task go with it.
            if run["failures"]:
                last = run["failures"][-1]
                for f in reversed(run["failures"]):
                    if f["task"] != last["task"] or f["play"] != last["play"]:
                        break
                    if f["host"] == last["host"]:
                        f["outcome"] = "ignored"
        elif line.startswith("skipping: no hosts matched"):
            run["no_hosts"].append(play or "?")
        elif "Could not match supplied host pattern, ignoring:" in line:
            name = line.split("ignoring:")[1].strip()
            if run["recap"]:
                run.setdefault("next_unmatched", []).append(name)
            else:
                run["unmatched"].append(name)
        elif "provided hosts list is empty" in line or "No inventory was parsed" in line:
            run["empty_inventory"] = True
        elif line.startswith("FAILED - RETRYING"):
            run["retries"] += 1
        else:
            m = STATUS.match(line)
            if m and m.group(2):
                name = m.group(2).split(" -> ")[0]
                run["last_task"][name] = run["tasks"]
                run["play_hosts"].add(name)
                if task and task.startswith("handler: "):
                    run["handler_hosts"].add(name)
        i += 1
    if used(run):
        runs.append(run)
    for r in runs:
        settle(r)
    return runs


def settle(run):
    """Mark failures that a rescue block handled, using the recap counts.

    A host stops at its first failure that nothing handles, so the rescued ones come first.
    """
    if not run["recap"]:   # cut log: a host that went on to a later task was not stopped by this one
        for f in run["failures"]:
            if f["outcome"] == "stopped" and run["last_task"].get(f["host"], 0) > f["number"]:
                f["outcome"] = "rescued"
    for host, row in run["recap"].items():
        left = row["rescued"]
        seen = []
        for f in run["failures"]:
            if f["host"] != host or f["outcome"] != "stopped" or f["unreachable"]:
                continue
            key = (f["play"], f["task"])
            if key not in seen:
                if left <= 0:
                    break
                left -= 1
                seen.append(key)
            f["outcome"] = "rescued"


# ---------------------------------------------------------------- causes

def R(key, title, pattern, fix, scope="any"):
    return {"key": key, "title": title, "rx": re.compile(pattern, re.I | re.S), "fix": fix, "scope": scope}


# scope: ssh = only when the host could not be reached; task = only failed tasks; run = playbook errors; any
RULES = [
    R("hostkey-changed", "The server's SSH host key changed", r"REMOTE HOST IDENTIFICATION HAS CHANGED|host key .{0,80}has changed",
      "Find out why first: a rebuilt server is normal, an unexplained change is not. Compare the fingerprint on the "
      "server's console (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`), then remove the old key with "
      "`ssh-keygen -R {host}` and add the new one.", "ssh"),
    R("hostkey-unknown", "The SSH host key is not known on the control node",
      r"host key is known for|Host key verification failed|authenticity of host|Host Key checking is enabled",
      "Add the key before the run: `ssh-keyscan -H {host} >> ~/.ssh/known_hosts` (with `-p PORT` for another port), "
      "and compare the fingerprint. In CI, store the known_hosts lines as a variable. Turning host key checking off "
      "removes the protection against connecting to the wrong server.", "any"),
    R("sshpass-missing", "sshpass is not installed on the control node", r"install the sshpass program",
      "Install `sshpass` on the machine that runs ansible-playbook, or switch to SSH keys and drop `ansible_password` "
      "and `--ask-pass`.", "any"),
    R("ssh-key-file", "The SSH private key cannot be used",
      r"UNPROTECTED PRIVATE KEY|bad permissions|error in libcrypto|Load key .{0,200}(invalid format|Permission denied|No such file)|no such identity",
      "`chmod 600` the key file. For \"invalid format\" or \"libcrypto\", the key was damaged when it was copied: it needs "
      "Unix line endings and a newline at the end (a common fault with CI variables).", "ssh"),
    R("ssh-too-many-keys", "SSH offered too many keys", r"Too many authentication failures",
      "Name the key with `ansible_ssh_private_key_file` and add `-o IdentitiesOnly=yes` to `ansible_ssh_common_args`.", "ssh"),
    R("ssh-password", "The SSH password was refused", r"Invalid/incorrect password",
      "Check `ansible_user` and `ansible_password` (or what you type at `--ask-pass`) for this host, and that the "
      "server allows password logins (`PasswordAuthentication`).", "ssh"),
    R("ssh-auth", "SSH login refused", r"Permission denied \(|Permission denied, please try again|Authentication (?:or permission )?failure|Failed to authenticate",
      "Test the same login: `ssh -i KEY {user}@{host}`. Check three things: the user (`ansible_user` or `remote_user`; "
      "without one Ansible uses your local user name), the key (`ansible_ssh_private_key_file`), and that the public "
      "key is in that user's `~/.ssh/authorized_keys`.", "ssh"),
    R("ssh-dns", "The host name does not resolve", r"Could not resolve hostname|Name or service not known|nodename nor servname|Temporary failure in name resolution",
      "Set `ansible_host=<IP or real name>` for {host} in the inventory, or fix the DNS or VPN on the control node.", "ssh"),
    R("ssh-refused", "Nothing accepts SSH on that address and port", r"Connection refused",
      "Check `ansible_host` and `ansible_port`, and that sshd runs on the server (`ss -ltnp | grep ssh`). A server "
      "that is still booting refuses connections too: use `ansible.builtin.wait_for_connection` with `gather_facts: false`.", "ssh"),
    R("ssh-timeout", "The SSH connection timed out", r"timed out|timeout",
      "A firewall or security group drops port 22 from the control node, the address is wrong, or the server is down. "
      "Test with `nc -vz {host} 22` from the machine that runs Ansible.", "ssh"),
    R("ssh-route", "No network route to the host", r"No route to host|Network is unreachable",
      "Check the address, the VPN or bastion (`ProxyJump` in `ansible_ssh_common_args`) and the server's firewall.", "ssh"),
    R("ssh-closed", "The server closed the SSH connection", r"Connection (?:closed|reset)|Shared connection to|kex_exchange|banner exchange",
      "Look at the server's auth log for the reason (fail2ban, MaxStartups, AllowUsers, a full disk). If it only "
      "happens with many hosts, lower `forks`.", "ssh"),
    R("remote-tmp", "Ansible could not create its temporary directory on the target",
      r"Failed to create temporary directory|failed to create temporary (?:dir|file)",
      "The login user has no writable home, or the disk is full. Check `df -h` and `df -i` on {host}, or set "
      "`ansible_remote_tmp: /tmp/.ansible-${{USER}}/tmp`."),
    R("transfer", "Ansible could not copy its files to the target", r"failed to transfer file|sftp.{0,40}(?:not found|failed|closed)|subsystem request failed",
      "The server's SFTP subsystem is missing or broken, or the disk is full. Check `Subsystem sftp` in sshd_config "
      "and `df -h`; `ansible_ssh_transfer_method=piped` works around a missing SFTP."),
    R("winrm", "The WinRM connection failed", r"\bwinrm\b|\bntlm:|\bkerberos:|\bcredssp\b",
      "Check that `pywinrm` is installed on the control node, and `ansible_port` (5985 HTTP, 5986 HTTPS), "
      "`ansible_winrm_transport` and the user for {host}."),
    R("vault-none", "A vault-encrypted file was used without a vault password", r"no vault secrets found",
      "Pass `--ask-vault-pass`, `--vault-password-file FILE` or `--vault-id LABEL@FILE`, or set `vault_password_file` in "
      "ansible.cfg. In CI, write the password from a secret variable to a temporary file."),
    R("vault-wrong", "The vault password does not decrypt the file", r"Decryption failed|no vault secrets were found that could decrypt|HMAC verification failed",
      "The password is wrong for this file. Files can be encrypted with different passwords: check the vault ID in "
      "the first line of the file and pass one `--vault-id` per password. A trailing space in the password file also breaks it."),
    R("sudo-missing-password", "sudo asks for a password and Ansible has none", r"Missing sudo password|sudo: a password is required|Missing \w+ password",
      "Run with `--ask-become-pass` (`-K`), put `ansible_become_password` in a vault file, or give the deploy user "
      "passwordless sudo with a file in /etc/sudoers.d (check it with `visudo -cf`)."),
    R("sudo-wrong-password", "The sudo password was refused", r"Incorrect (?:sudo|su|\w+) password|Sorry, try again|su: Authentication failure",
      "`ansible_become_password` (or the `-K` answer) must be the password of the user that logs in, on this host."),
    R("sudo-denied", "The login user is not allowed to use sudo", r"is not in the sudoers file|is not allowed to (?:run sudo|execute)|may not run sudo",
      "Add the user to the `sudo` (Debian, Ubuntu) or `wheel` (RHEL) group, or give it a rule in /etc/sudoers.d. A rule "
      "limited to some commands does not work: Ansible runs Python through sudo."),
    R("sudo-tty", "sudo wants a terminal", r"sudo: (?:sorry, )?you must have a tty|a terminal is required to (?:read|authenticate)|no tty present",
      "Remove `requiretty` from sudoers for this user (or set `pipelining = False`), and pass the become password with `-K`."),
    R("sudo-prompt-timeout", "Privilege escalation timed out", r"waiting for (?:a )?privilege escalation prompt|privilege output closed",
      "sudo is slow to answer, often because the host cannot resolve its own name: add it to /etc/hosts. Otherwise "
      "raise `timeout` in ansible.cfg, and check the become password."),
    R("sudo-not-installed", "sudo is not installed on the target", r"sudo: (?:command )?not found",
      "Install sudo on {host}, or log in as root and drop `become`, or use `become_method: su`."),
    R("become-unprivileged", "Becoming a non-root user failed on the temporary files",
      r"temporary files Ansible needs to create when becoming an unprivileged user",
      "Install the `acl` package on the target (a task with `become: true` as root before this one). Do not set "
      "`allow_world_readable_tmpfiles` for tasks with secrets."),
    R("python-missing", "The configured Python is not on the target",
      r"module interpreter '[^']*' was not found|/python[\d.]*: (?:not found|No such file)|python[\d.]*: command not found|"
      r"probably need to set the interpreter|No python interpreters found",
      "Set `ansible_python_interpreter` for {host} to a Python that exists there (`ls /usr/bin/python3*`), or remove the "
      "setting. On an image without Python, install it first with `ansible.builtin.raw` and `gather_facts: false`."),
    R("python-target-old", "The target's Python is too old for this Ansible",
      r"future feature annotations is not defined|requires a minimum of Python",
      "ansible-core 2.17 dropped Python 2.7 and 3.6 on managed hosts, and later releases dropped more. Install a newer Python on {host} "
      "and point `ansible_python_interpreter` at it, or run this host with ansible-core 2.16."),
    R("python-target-new", "The target's Python is too new for this Ansible", r"No module named '?ansible\.module_utils\.six\.moves",
      "Old Ansible releases do not work with Python 3.12+ on the target. Upgrade ansible-core on the control node, or "
      "set `ansible_python_interpreter` to an older Python on {host}."),
    R("python-library", "A Python library the module needs is missing on the target",
      r"Failed to import the required Python library|Could not import the [\w.-]+ module|must be installed and visible from|"
      r"(?:MySQL-python|PyMySQL|psycopg2?|boto3?|docker|passlib|python3-apt|libselinux-python)[^\n]{0,60}(?:is |are )?required",
      "Install the library named above on the host that runs the task ({host}), for the Python named in the message. "
      "If `ansible_python_interpreter` points at a virtualenv or a self-built Python, system packages such as python3-apt are not "
      "visible to it: use the system Python."),
    # playbook errors
    R("module-missing", "Ansible does not know a module", r"couldn't resolve module/action '([^']+)'|The module (\S+) was not found in configured module paths",
      "{collection}"),
    R("role-missing", "A role was not found", r"the role '([^']+)' was not found",
      "Install it before the run: `ansible-galaxy role install -r requirements.yml` (list `{subject}` there). For your own role, "
      "check the folder name under `roles/` and `roles_path` in ansible.cfg."),
    R("yaml", "The YAML does not parse", r"YAML parsing failed|Syntax Error while loading YAML|unable to read either as JSON nor YAML|mapping values are not allowed",
      "{yaml}"),
    R("task-keys", "A task has two actions or a misspelled keyword", r"conflicting action statements: ([^\n]+)", "{conflict}"),
    R("bad-keyword", "A keyword is not valid at this level", r"'([^']+)' is not a valid attribute for a (\w+)",
      "Check the spelling and the indentation of `{subject}`: it is usually a module option or task keyword that sits one level too high."),
    R("no-action", "A task has no action", r"no module/action detected in task",
      "The module name is misspelled or indented wrongly, or its collection is not installed."),
    R("handler-missing", "A notified handler does not exist", r"requested handler '([^']+)' was not found",
      "The text after `notify:` must match a handler's `name` or `listen` exactly, including upper and lower case. The "
      "handler must be in the play's `handlers:` or in a role the play uses."),
    R("include-missing", "An included file was not found",
      r"Could not find or access '([^']+\.ya?ml)'(?=[^\n]*on the Ansible Controller|\n)|Unable to retrieve file contents",
      "Check the path. Relative paths start at the role's `tasks/` folder or the playbook's folder. A file that is in "
      ".gitignore exists on your machine and not in CI."),
    R("limit", "No host matches the pattern or --limit", r"--limit does not match any hosts|Specified inventory, host pattern",
      "Compare the pattern with `ansible-inventory -i INVENTORY --graph`."),
    R("params-unsupported", "The module got an option it does not have", r"Unsupported parameters for \(([^)]+)\) module: ([^.]+)\.", "{params}"),
    R("params-missing", "A required module option is missing",
      r"missing required arguments?: ([^\n]+)|(?m:^(?:Task failed: )?(?:\w+ failed: )?([\w, ]+) is required\s*$)|one of the following is required: ([^\n]+)",
      "Add `{subject}` to the task. If it comes from a variable with `default(omit)`, the variable is empty for this host."),
    R("params-value", "A module option has a value that is not allowed", r"value of (\w+) must be one of: ([^\n]+?), got: ([^\n]+)",
      "Use one of the listed values for `{subject}`."),
    # variables and templates
    R("fact-missing", "A fact is used that was not gathered", r"'(ansible_(?!host\b|user\b|port\b|password\b|become)\w+)' is undefined",
      "`{subject}` comes from fact gathering. The play has `gather_facts: false`, gathering uses a subset, or this host "
      "does not have it (for example no default IPv4 route). Run `ansible.builtin.setup` first or guard with `is defined`."),
    R("hostvars", "hostvars of a host that is not in the inventory", r"hostvars\[\\?['\"]([^'\"\\]+)",
      "`{subject}` is not in the inventory used for this run, or is spelled differently. Check with `ansible-inventory --graph`. "
      "For facts of another host, gather them there first in the same run."),
    R("undefined", "An undefined variable", r"'([A-Za-z_][\w.]*)' is undefined", "{undefined}"),
    R("attribute", "A variable exists but does not have the key that is used",
      r"(?:'[\w. ]+ object'|object of type '\w+') has no attribute '?([\w-]+)'?", "{attribute}"),
    R("filter", "An unknown filter or test", r"No (?:filter|test) named '([^']+)'|Could not load \"?'?([\w.]+)",
      "`{subject}` is misspelled or comes from a collection that is not installed. Use the full name "
      "(for example `community.general.json_query`), and install its Python library on the control node."),
    R("template-syntax", "A Jinja2 template does not parse", r"template error while templating string|Syntax error in template|TemplateSyntaxError",
      "Look for an unclosed `{{{{ }}}}` or `{{% %}}`, a missing `endif` or `endfor`, or literal braces in the file (wrap them in "
      "`{{% raw %}}...{{% endraw %}}`)."),
    R("conditional-type", "A when: condition is not true or false", r"Conditional result .{0,40}derived from value of type|Conditionals must have a boolean result",
      "ansible-core 2.19 and later refuse text or numbers as a condition. Write a comparison, or convert it: `when: my_flag | bool`, "
      "`when: my_list | length > 0`."),
    R("lookup-file", "A lookup did not find its file", r"lookup (?:plugin 'file' failed|had an issue accessing the file)|Unable to access the file '([^']+)'",
      "Lookups read on the control node, not on the target. Check the path relative to the playbook or the role's `files/`. To read a file on "
      "the target use `ansible.builtin.slurp`."),
    # target state
    R("apt-lock", "Another process holds the apt or dpkg lock", r"Could not get lock|Unable to (?:lock|acquire the dpkg)|dpkg frontend lock|lock-frontend|is another process using it",
      "Usually unattended-upgrades right after boot. Add `lock_timeout: 300` to the apt task instead of deleting the lock file."),
    R("dpkg-broken", "dpkg was interrupted earlier", r"dpkg was interrupted|dpkg --configure -a|unmet dependencies|held broken packages",
      "On {host}, run `sudo dpkg --configure -a` and `sudo apt-get -f install`, read what fails there, then run the playbook again."),
    R("apt-repo", "A package repository cannot be used", r"NO_PUBKEY|does not have a Release file|is not signed|Failed to update apt cache|Failed to fetch|apt cache update failed|Cannot download repodata|repomd\.xml",
      "Run `sudo apt-get update` (or `dnf makecache`) on {host} and read the failing repository. Usual causes: a release "
      "name the repository does not publish, a missing signing key (`signed-by`), a proxy, or an end-of-life release."),
    R("package-missing", "A package does not exist in the host's repositories",
      r"No package matching '([^']+)'|No package (\S+) available|Unable to locate package (\S+)|nothing provides (\S+)|Failed to install some of the specified packages",
      "Add `update_cache: true` (a fresh image has an empty cache). If it is still missing, check the name for this "
      "distribution and release, and that its repository was added before this task."),
    R("package-version", "The pinned package version is not available", r"no available installation candidate for (\S+)|Version '([^']+)' for '[^']+' was not found",
      "Repositories drop old versions. See what exists with `apt-cache madison <package>` on {host}, then change the pin or use a wildcard (`curl=8.5.*`)."),
    R("pip", "pip could not install a package", r"No matching distribution found for ([^\n]+)|externally-managed-environment",
      "Check the name, the version and the target's Python version. For \"externally-managed-environment\", install into a "
      "virtualenv with the `virtualenv:` option."),
    R("disk-full", "The disk is full on the target", r"No space left on device|not enough free space|Disk quota exceeded",
      "Check `df -h` and `df -i` on {host}. Old kernels, journald logs and Docker images are the usual space users."),
    R("no-systemd", "The target does not run systemd", r"System has not been booted with systemd|Failed to connect to bus",
      "Containers and WSL usually have no systemd. Skip service tasks there with "
      "`when: ansible_facts['service_mgr'] == 'systemd'`, or test in an image that boots systemd."),
    R("service-missing", "The service does not exist on the target", r"Could not find the requested service ([^\s:]+)|Unit (\S+?)(?:\.service)? (?:could not be found|not found)",
      "The package was not installed, the unit has another name on this distribution (ssh/sshd, apache2/httpd, cron/crond), "
      "or a new unit file needs `daemon_reload: true`."),
    R("service-start", "A service was configured but does not start", r"Unable to (?:re)?start service ([^\s:]+)|Job for (\S+) failed",
      "Ansible only passes the message on. The reason is on {host}: `systemctl status {subject}` and "
      "`journalctl -u {subject} -n 50 --no-pager`. Usual causes: a wrong config file (add `validate:` to the template task) or a port in use."),
    R("docker-daemon", "Docker cannot be reached on the target", r"Error connecting: Error while fetching server API version|Cannot connect to the Docker daemon|docker\.sock",
      "Start Docker, and run the task with `become: true` or add the user to the `docker` group and reconnect "
      "(`ansible.builtin.meta: reset_connection`)."),
    R("src-missing", "A file to copy is not on the control node", r"Could not find or access '([^']+)'",
      "`src` is read on the control node: put it in the role's `files/` or `templates/`, or next to the playbook. If the "
      "file is already on the target, add `remote_src: true`. In CI, check that the file is committed."),
    R("git-access", "git could not read the repository", r"Could not read from remote repository|does not appear to be a git repository|Authentication failed for|could not read Username|Repository not found",
      "The clone runs on {host} as the task's user. That user needs a deploy key (`key_file:`) or SSH agent forwarding, and "
      "the git server's host key (`accept_newhostkey: true`). `become: true` drops the forwarded agent."),
    R("path-missing", "A path does not exist on the target",
      r"Destination directory (\S+) does not exist|Destination (\S+) does not exist|Source '?([^\s']+)'? (?:does not exist|not found)|file \((\S+)\) is absent|Path (\S+) does not exist",
      "Create it first with `ansible.builtin.file: state=directory` (or `create: true` for lineinfile), or find the "
      "earlier task that should have made it and was skipped."),
    R("user-missing", "A user or group does not exist on the target", r"failed to look up (?:user|group) (\S+)|Group (\S+) does not exist|unknown (?:user|group):? (\S+)",
      "Create `{subject}` with `ansible.builtin.user` or `ansible.builtin.group` before this task. In check mode the "
      "account is not there yet on a new host."),
    R("validate", "The new file did not pass its validate: command", r"failed to validate",
      "The file was not replaced, so the old version is still in place. The validator's message above names the line; "
      "fix the template."),
    R("rate-limit", "A server limits the number of requests", r"\b429\b.{0,40}Too Many|toomanyrequests|rate limit",
      "Log in to the registry or API, spread the requests with `throttle: 1`, or use a mirror."),
    R("tls", "A TLS certificate was not accepted", r"CERTIFICATE_VERIFY_FAILED|certificate verify failed|Failed to validate the SSL certificate|certificate has expired",
      "Check the clock on {host} and install `ca-certificates`; behind a company proxy add its CA. `validate_certs: false` hides the problem."),
    R("command-missing", "A command is not found on the target", r"\[Errno 2\] No such file or directory: b?'([^']+)'|(?:\d+: )?([\w./-]+): (?:command )?not found\b",
      "`{subject}` is not installed or not in PATH. Ansible does not read ~/.bashrc or ~/.profile, so tools from nvm, pyenv or ~/.local/bin "
      "are missing: use the full path, or set `environment: PATH`."),
    R("permission", "The task's user may not write or read there",
      r"(\S+) not writable|Permission denied|\[Errno 13\]|are you root|has to be run under the root user|must be root|Operation not permitted|Interactive authentication required|Access denied",
      "Add `become: true` to the task or play. If it already has it, check `become_user`, SELinux (`ausearch -m avc -ts recent`) and read-only or NFS mounts."),
    R("http-status", "An HTTP request got the wrong answer", r"Status code was (?!-1)(\d+) and not|HTTP Error (\d+)",
      "Status {subject}: call the same URL with curl from {host}. For 401 or 403 check the credentials, for 404 the version in the URL, "
      "for 502 or 503 whether the app behind it started."),
    R("net-refused", "A network service refused the connection", r"Connection refused|Errno 111",
      "Nothing listens on that address and port, seen from {host}. Start the service first, and wait for it with "
      "`ansible.builtin.wait_for` or `retries` and `until`. Remember that 127.0.0.1 is the target, not your machine."),
    R("net-dns", "The target cannot resolve a name", r"Name or service not known|Temporary failure in name resolution|Could not resolve host",
      "Fix DNS on {host} (`resolvectl status`, /etc/resolv.conf), or the proxy settings in `environment:`."),
    R("wait-timeout", "Waiting for a port or file timed out", r"Timeout when waiting for ([^\n]+)|timed out waiting",
      "The service did not come up in time, so look at its log on {host} first. Raise `timeout` only when it is just slow."),
    R("async-timeout", "An async task ran out of time", r"async task did not complete within the requested time",
      "Raise `async:` above the real run time. The command may have been stopped halfway: check its state on {host} before running again."),
    R("net-timeout", "A network request timed out", r"timed out",
      "Test the same address from {host}: outbound firewall, proxy or DNS. Then add `timeout`, `retries` and `until`."),
    R("oom", "The process was killed", r"\bKilled\b|Out of memory|Cannot allocate memory",
      "Probably out of memory: check `dmesg -T | grep -i oom` on {host}. Small servers need swap for builds and large package installs."),
]
BY_KEY = dict((r["key"], r) for r in RULES)


HOST = "\x00"   # stands for the host name in a fix until all hosts of a cause are known


def name_hosts(text, hosts):
    if len(hosts) == 1:
        return text.replace(HOST, hosts[0])
    pieces = text.split("`")   # odd pieces are commands
    return "`".join(p.replace(HOST, "HOST" if i % 2 else "the host" if not hosts else "these hosts") for i, p in enumerate(pieces))


def subject_of(match):
    for g in match.groups():
        if g:
            return g.strip().strip("'\"`").rstrip(".,")
    return ""


def readable(text):
    """The message without Ansible's repeated wrappers and the 'offending line' help text."""
    text = re.split(r"\n\nThe error appears to|\nThe error appears to|\nOrigin: |\n\n<<< caused by", text)[0]
    text = re.sub(r"^(?:(?:Task|Module|Action) failed: ?)+", "", text.strip())
    text = re.sub(r"^The task includes an option with an undefined variable\.+ The error was: ", "", text)
    text = re.sub(r"Finalization of task args for '[^']+' failed: ", "", text)
    m = re.match(r"^(.{8,}?)\.? \1\.?$", text, re.S)   # 2.16 and older print the reason twice
    if m:
        text = m.group(1)
    else:
        m = re.match(r"^(.*?: )?(.{8,}?)\. \2$", text, re.S)
        if m:
            text = (m.group(1) or "") + m.group(2)
    return text.strip()


def tail(text, count=4):
    lines = [l.rstrip() for l in as_text(text).strip().split("\n") if l.strip()]
    return lines[-count:]


def classify(f, hints):
    data = f["data"]
    msg = f["msg"]
    parts = [f["error_text"] or msg, msg]
    parts += [as_text(data.get(k)) for k in ("stderr", "module_stderr", "module_stdout")]
    failed_modules = data.get("failed_modules")
    if isinstance(failed_modules, dict):
        parts.append(as_text(list(failed_modules.values())))
    items = data.get("results")
    if isinstance(items, list):
        parts += [as_text(r.get("msg")) for r in items if isinstance(r, dict) and r.get("failed")]
    text = "\n".join(p for p in parts if p)
    text = re.sub(r"\n\nThe offending line appears.*?(?=\n\n\n|\Z)", "", text, flags=re.S)
    is_ssh = f["unreachable"] or "Failed to connect to the host via ssh" in text
    if f["censored"]:
        return cause("no-log", "The reason is hidden by no_log", "", "Run it again for one host with `-vvv` in a safe place and "
                     "`no_log: \"{{ hide_secrets | default(true) }}\"`, then `-e hide_secrets=false`. Do not keep that log.")
    if data.get("assertion") is not None or re.match(r"^(Task failed: Action failed: )?Assertion failed", msg):
        what = as_text(data.get("assertion"))
        return cause("assert", "An assert in the playbook was false", what,
                     "The condition `%s` is false on this host. Print the values with `ansible.builtin.debug` or `-v`, and correct "
                     "the variable or the host, not the assert." % what if what else "Look at the condition in the task.")
    if (re.search(r"non-zero return code", msg) and data.get("rc") is not None):
        rc = as_text(data.get("rc"))
        rule, m = match_rules(text, is_ssh, only=("command-missing", "permission", "disk-full", "git-access", "apt-lock", "dpkg-broken",
                                                  "docker-daemon", "net-refused", "net-dns", "no-systemd", "oom", "tls", "pip", "rate-limit",
                                                  "sudo-missing-password", "service-start"))
        if rule and not (rule["key"] == "command-missing" and rc not in ("127", "2")):
            return build(rule, m, f, hints)
        if rc == "137":
            return cause("oom", BY_KEY["oom"]["title"], "", BY_KEY["oom"]["fix"].format(host=HOST))
        extra = ("The command printed nothing. `grep` returns 1 when it finds nothing and `diff` returns 1 for a difference; if that is fine, "
                 "say so with `failed_when`." if not tail(data.get("stderr")) and not tail(data.get("stdout"))
                 else "The reason is in the command's own output above.")
        return cause("command-rc", "A command returned an error (rc %s)" % rc, as_text(data.get("cmd"))[:120],
                     extra + " Run the same command on %s as the task's user to reproduce it." % HOST)
    job = data.get("async_result")
    if isinstance(job, dict) and not job.get("finished"):   # 2.19+ reports this as "unparsable results"
        return build(BY_KEY["async-timeout"], re.match("", ""), f, hints)
    rule, m = match_rules(text, is_ssh)
    if rule:
        return build(rule, m, f, hints)
    if as_text(data.get("module_stderr")) or "MODULE FAILURE" in msg:
        return cause("module-crash", "The module crashed on the target", "",
                     "The last lines of the traceback are above. Run again with `-vvv` for all of it. A plugin or collection that "
                     "does not fit the ansible-core version is the usual cause.")
    if f["unreachable"]:
        return cause("unreachable", "The host could not be reached", "", "Try `ansible %s -m ping -vvv` to see the full SSH command and its answer." % HOST)
    return cause("other", "The task reported an error", readable(msg)[:80],
                 "Ansible has no more detail than this message. If it comes from an `ansible.builtin.fail` task, the playbook's author "
                 "wrote it; otherwise run again with `-vvv --limit %s`." % HOST)


def match_rules(text, is_ssh, only=None):
    for rule in RULES:
        if only and rule["key"] not in only:
            continue
        if rule["scope"] == "ssh" and not is_ssh:
            continue
        m = rule["rx"].search(text)
        if m:
            return rule, m
    return None, None


def cause(key, title, subject, fix):
    return {"key": key, "title": title, "subject": subject, "fix": fix}


def build(rule, m, f, hints):
    subject = subject_of(m)
    host = HOST
    user = "USER"
    um = re.search(r"([\w.-]+)@[\w.:-]+: Permission denied", f["msg"])
    if um:
        user = um.group(1)
    special = {"{collection}": fix_module, "{yaml}": fix_yaml, "{conflict}": fix_conflict, "{params}": fix_params,
               "{undefined}": fix_undefined, "{attribute}": fix_attribute}
    if rule["fix"] in special:
        fix, subject = special[rule["fix"]](subject, m, f, hints)
    else:
        fix = rule["fix"].format(host=host, user=user, subject=subject or "it", collection="", yaml="")
    if rule["key"].startswith("ssh-") or rule["key"].startswith("hostkey"):
        subject = ""
    return cause(rule["key"], rule["title"], subject, fix)


def fix_module(subject, m, f, hints):
    parts = subject.split(".")
    if len(parts) >= 3:
        coll = ".".join(parts[:2])
    else:
        coll = COLLECTIONS.get(subject)
    if coll == "ansible.builtin":
        return "`%s` is not in ansible.builtin: check the spelling with `ansible-doc -l | grep %s`." % (subject, parts[-1]), subject
    if not coll:
        return ("`%s` is misspelled, or its collection is not installed. `ansible-doc -l | grep %s` shows what this machine has. "
                "Use the full name (namespace.collection.module)." % (subject, parts[-1])), subject
    fix = "`%s` is in the collection `%s`, which is not installed on the control node (or is too old to have it): `ansible-galaxy collection install %s`." % (
        subject, coll, coll)
    if hints and hints.get("requirements") is not None:
        if coll in hints["requirements"]:
            fix += " It is listed in %s, so the step `ansible-galaxy collection install -r` is missing or ran for another user or virtualenv." % hints["requirements_file"]
        else:
            fix += " Add it to %s so CI and colleagues get it too." % hints["requirements_file"]
    else:
        fix += " List it in requirements.yml. The `ansible-core` package has no collections; the larger `ansible` package has the common ones."
    return fix, subject


def fix_yaml(subject, m, f, hints):
    text = f["msg"]
    if "missing quotes" in text or "unhashable" in text:
        return 'A value that starts with `{{` needs quotes around all of it: `msg: "{{ foo }}"`.', "quotes"
    if "\\t" in text or "tab" in text.lower():
        return "Replace the tab with spaces: YAML does not allow tabs for indentation.", "tab"
    if "expected key" in text:
        return "The indentation of this line does not match its neighbours. Line it up with the other keys of the same task.", "indentation"
    if "mapping values are not allowed" in text or "Mapping values" in text:
        return "A value contains `: `, or the line above is not finished. Put quotes around the value.", "colon"
    return "Fix the line shown above; the real mistake can be one or two lines earlier. Check with `ansible-playbook --syntax-check`.", ""


def fix_conflict(subject, m, f, hints):
    names = [n.strip() for n in subject.split(",")]
    for name in names:
        near = difflib.get_close_matches(name, TASK_WORDS, 1, 0.7)
        if near and name not in TASK_WORDS:
            return "`%s` looks like a misspelled `%s`. Ansible takes an unknown key for a second module." % (name, near[0]), subject
    return ("One task can run one module, and this one has %s. Split it in two (a `- name:` is missing), or correct the "
            "misspelled keyword or option." % " and ".join("`%s`" % n for n in names)), subject


def fix_params(subject, m, f, hints):
    module, bad = m.group(1), m.group(2)
    rest = f["msg"] + f["error_text"]
    known = re.search(r"Supported parameters include: (.+?)(?:\.\s*$|\.\n|\.$|$)", rest, re.S)
    words = re.findall(r"[a-z_]{2,}", known.group(1)) if known else []
    tips = []
    for name in [b.strip() for b in bad.split(",")]:
        near = difflib.get_close_matches(name, words, 1, 0.6)
        if name in TASK_WORDS:
            tips.append("`%s` is a task keyword: indent it at the level of the module name." % name)
        elif near:
            tips.append("`%s` is probably `%s`." % (name, near[0]))
    text = " ".join(tips) or ("Check the option's spelling with `ansible-doc %s`. If the documentation has it, the installed "
                              "collection is older than the documentation." % module)
    return text, "%s: %s" % (module, bad)


def fix_undefined(name, m, f, hints):
    name = name.split(".")[0]
    fix = ["`%s` has no value for this host." % name]
    if hints:
        places = hints["vars"].get(name)
        if places:
            fix.append("The project does define it, in %s: that file does not apply to %s, or the task that sets it was skipped or runs later." % (
                ", ".join("`%s`" % p for p in places[:3]), HOST))
        else:
            near = difflib.get_close_matches(name, list(hints["vars"]), 1, 0.75)
            if near:
                fix.append("The project never defines it, but it does define `%s` (in `%s`): probably a typo." % (near[0], hints["vars"][near[0]][0]))
            else:
                fix.append("The project never defines it. Add it to group_vars or the role's `defaults/main.yml`, or pass it with `-e`.")
    else:
        fix.append("Check the spelling, which group_vars or host_vars file sets it, and that this host is in that group "
                   "(`ansible-inventory --host %s`). Use `| default(...)` only when it is optional." % HOST)
    return " ".join(fix), name


def fix_attribute(name, m, f, hints):
    if name in ("stdout", "stdout_lines", "stderr", "stderr_lines", "rc", "results", "content", "json", "stat"):
        return ("`%s` belongs to a registered result. The task that registers it was skipped by its `when`, was a loop (then use `.results`), or "
                "failed. A skipped task still sets the variable, without `%s`: use the same `when` here, or `is not skipped`." % (name, name)), name
    return ("The dictionary has no key `%s` for this host. Print it with `ansible.builtin.debug: var=...`. group_vars and host_vars do not merge "
            "dictionaries: a host-level one replaces the whole group-level one." % name), name


# ---------------------------------------------------------------- project

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "collections", ".tox", "molecule"}


def scan_project(root):
    """Names of variables, inventory groups and required collections. Values are never kept."""
    found, groups, tasks, req, req_file = {}, set(), {}, None, None

    def add(name, where):
        found.setdefault(name, [])
        if where not in found[name]:
            found[name].append(where)

    count = 0
    for base, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for fn in sorted(files):
            full = os.path.join(base, fn)
            rel = os.path.relpath(full, root)
            parts = rel.replace(os.sep, "/").split("/")
            try:
                if count > 5000 or os.path.getsize(full) > 1000000:
                    continue
                with open(full, encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
            except OSError:
                continue
            count += 1
            shown = "/".join(parts)
            is_yaml = fn.endswith((".yml", ".yaml"))
            if fn in ("requirements.yml", "requirements.yaml") and "/roles/" not in "/" + shown:
                got = set(re.findall(r"\b([a-z_0-9]+\.[a-z_0-9]+)\b", text))
                if req is None or len(parts) < 3:
                    req, req_file = (req or set()) | got, req_file or shown
                continue
            if is_yaml:
                for n, l in enumerate(text.split("\n"), 1):
                    m = re.match(r"^\s*(?:- )?(?:name:|\{\s*name:)\s*(.+?)\s*$", l) or re.match(r"^\s*- \{\s*name:\s*([^,}]+)", l)
                    if m:
                        tasks.setdefault(m.group(1).strip("'\""), []).append((shown, n, None))
            in_vars = any(p in ("group_vars", "host_vars", "vars", "defaults") for p in parts[:-1])
            if text.startswith("$ANSIBLE_VAULT"):
                continue
            if in_vars and (is_yaml or "." not in fn):
                for name in re.findall(r"^([A-Za-z_]\w*)\s*:", text, re.M):
                    add(name, shown)
            elif is_yaml:
                for name in re.findall(r"^\s*register:\s*['\"]?([A-Za-z_]\w*)", text, re.M):
                    add(name, shown)
                for m in re.finditer(r"^([ -]*)(?:vars|(?:ansible\.builtin\.)?set_fact|vars_prompt)\s*:[ ]*\n((?:\1[ ]+.*\n?|\s*\n)+)", text, re.M):
                    body = [l for l in m.group(2).split("\n") if l.strip()]
                    if not body:
                        continue
                    pad = len(body[0]) - len(body[0].lstrip())
                    for l in body:
                        k = re.match(r"^ {%d}([A-Za-z_]\w*)\s*:" % pad, l)
                        if k:
                            add(k.group(1), shown)
            if not is_yaml and re.search(r"^\[[\w.-]+(?::\w+)?\]\s*$", text, re.M) and not fn.endswith((".cfg", ".toml", ".j2", ".conf", ".md")):
                section = ""
                for l in text.split("\n"):
                    g = re.match(r"^\[([\w.-]+)(?::(\w+))?\]", l)
                    if g:
                        groups.add(g.group(1))
                        section = g.group(2) or "hosts"
                    elif section == "vars":
                        k = re.match(r"^([A-Za-z_]\w*)\s*=", l)
                        if k:
                            add(k.group(1), shown)
                    elif section == "hosts" and l.strip() and l[0] not in "#;":
                        for k in re.findall(r"\s([A-Za-z_]\w*)=", l):
                            add(k, shown)
    return {"vars": found, "tasks": tasks, "groups": groups, "requirements": req, "requirements_file": req_file}


# ---------------------------------------------------------------- analysis

def evidence(f):
    data, out = f["data"], []
    if f["censored"]:
        return ["output hidden by no_log"]
    text = readable(f["error_text"] or f["msg"])
    lines = [l.strip() for l in text.split("\n") if l.strip() and not l.strip().startswith("Searched in")
             and not re.match(r"^((Task|Action|Module) failed[.:]?\s*)+$", l.strip())]
    if data.get("cmd"):
        out.append("$ " + as_text(data["cmd"]))
    if "non-zero return code" in text:
        lines = []
    out += lines[:3]
    for k in ("stderr", "module_stderr", "module_stdout"):
        for l in tail(data.get(k)):
            if l.strip() not in " ".join(out):
                out.append(l.strip())
        if k == "stderr" and not tail(data.get("stderr")) and "non-zero return code" in f["msg"]:
            out += [l.strip() for l in tail(data.get("stdout"))]
    modules = data.get("failed_modules")
    if isinstance(modules, dict):
        for v in modules.values():
            if isinstance(v, dict):
                got = tail(v.get("module_stderr") or v.get("exception"), 1) or [as_text(v.get("msg"))]
                out += [l.strip() for l in got if l.strip()]
    if data.get("url") and str(data["url"]) not in " ".join(out):
        out.append("url: %s" % data["url"])
    return [mask(l if len(l) <= 260 else l[:257] + "...") for l in out][:8]


def error_cause(err, hints):
    f = {"data": {}, "msg": err["text"], "error_text": "", "host": "", "unreachable": False, "censored": False, "origin": err["origin"]}
    rule, m = match_rules(err["text"], False)
    if rule:
        return build(rule, m, f, hints)
    return cause("playbook-error", "Ansible stopped with an error", "", "Correct the line named above, then check with `ansible-playbook --syntax-check`.")


def analyze(runs, hints):
    result = []
    for run in runs:
        groups = {}
        order = []

        def put(c, bucket, f):
            key = (bucket, c["key"], c["title"] + (f["task"] or "") if c["key"] == "command-rc" else c["subject"])
            if key not in groups:
                groups[key] = {"key": c["key"], "title": c["title"], "subject": mask(c["subject"]), "fix": c["fix"], "bucket": bucket,
                               "hosts": [], "tasks": [], "items": [], "origins": [], "evidence": evidence(f) if "data" in f else [], "unreachable": False}
                order.append(key)
            g = groups[key]
            for name, value in (("hosts", f.get("host")), ("tasks", f.get("task")), ("items", mask(f["item"]) if f.get("item") else None)):
                if value and value not in g[name]:
                    g[name].append(value)
            for place in (f.get("origin"), f.get("also")):
                if not place:
                    continue
                o = "%s:%s" % place[:2] if place[1] else place[0]
                if o not in g["origins"]:
                    g["origins"].append(o)
            g["unreachable"] = g["unreachable"] or bool(f.get("unreachable"))

        for err in run["errors"]:
            c = error_cause(err, hints)
            f = {"task": err["task"], "origin": err["origin"], "also": err["also"], "host": None}
            put(c, "stopped", f)
            text = readable(err["text"])
            shown = [l.rstrip() for l in text.split("\n") if l.strip()
                     and not re.match(r"^(JSON: |We were unable to read|Syntax Error while loading)", l)]
            code = re.search(r"(?:The offending line appears to be:\n|Origin: [^\n]+\n)\n((?:.*\n?)+?)(?:\n\n|We could be|\Z)", err["text"])
            g = groups[order[-1]]
            if not g["evidence"]:
                g["evidence"] = [mask(l) for l in shown[:3]] or [mask(l.strip()) for l in err["text"].split("\n")[4:6]]
                if code:
                    g["evidence"] += [mask(l) for l in code.group(1).rstrip().split("\n") if l.strip()][:4]
        for f in run["failures"]:
            if not f["origin"] and hints:
                name = re.sub(r"^handler: ", "", f["task"])
                role, _, short = name.partition(" : ")   # tasks of roles print as "role : task"
                places = hints["tasks"].get(name) or [p for p in hints["tasks"].get(short, []) if "roles/" + role + "/" in p[0]]
                if len(places) == 1:
                    f["origin"] = places[0]
            put(classify(f, hints), f["outcome"], f)

        for g in groups.values():
            g["fix"] = name_hosts(g["fix"], g["hosts"])

        for play in run["no_hosts"]:
            fix = "Nothing ran for this play, and ansible-playbook still returns 0. Check the group with `ansible-inventory -i INVENTORY --graph`."
            names = run["unmatched"] or [play]
            if run["empty_inventory"]:
                fix = "No inventory was loaded, so only localhost exists. Pass `-i INVENTORY` or set `inventory` in ansible.cfg. " + fix
            elif hints and hints["groups"]:
                near = difflib.get_close_matches(names[0], sorted(hints["groups"]), 1, 0.6) or [
                    g for g in sorted(hints["groups"]) if len(g) > 2 and (g in names[0] or names[0] in g)]
                fix += " The inventory in the project has: %s.%s" % (
                    ", ".join("`%s`" % g for g in sorted(hints["groups"])[:10]), " Probably `%s` was meant." % near[0] if near else "")
            c = cause("no-hosts", "A play matched no hosts", play, fix)
            put(c, "stopped", {"task": None, "host": None, "origin": None})
            g = groups[order[-1]]
            g["evidence"] = ["PLAY [%s]: skipping: no hosts matched" % play] + ["host pattern not in the inventory: %s" % u for u in run["unmatched"]]

        hosts = {}
        for host, row in run["recap"].items():
            state = "unreachable" if row["unreachable"] else "failed" if row["failed"] else "ok"
            hosts[host] = dict(row, state=state, stopped_at=None, handlers_ran=host in run["handler_hosts"])
        for f in run["failures"]:
            if f["host"] not in hosts and f["outcome"] != "stopped":
                continue
            h = hosts.setdefault(f["host"], {"state": "failed", "changed": None, "ok": None, "stopped_at": None, "handlers_ran": False})
            if f["outcome"] == "stopped":
                h["stopped_at"] = f["task"]
                if not run["recap"]:
                    h["state"] = "unreachable" if f["unreachable"] else "failed"
        last_play_lost = bool(run["recap"] and run["play_hosts"]) and all(
            hosts.get(h, {}).get("state", "ok") != "ok" for h in run["play_hosts"])
        result.append({"last_play_lost": last_play_lost, "plays": run["plays"], "hosts": hosts, "groups": [groups[k] for k in order],
                       "complete": bool(run["recap"]) or bool(run["errors"]) or bool(run["no_hosts"]), "retries": run["retries"]})
    return result


def problems(analysis):
    return [g for r in analysis for g in r["groups"] if g["bucket"] == "stopped"]


def plural(n, word):
    return "%d %s%s" % (n, word, "" if n == 1 else "s")


def listing(names, limit=8):
    shown = ", ".join(names[:limit])
    return shown + (" and %d more" % (len(names) - limit) if len(names) > limit else "")


def cell(text):
    return mask(str(text)).replace("|", "\\|").replace("\n", " ")


def verdict(r):
    stop = [g for g in r["groups"] if g["bucket"] == "stopped"]
    hosts = r["hosts"]
    bad = [h for h, v in hosts.items() if v["state"] != "ok"]
    if not stop:
        if bad:
            return "The recap shows %s failed or unreachable, but the log has no failure lines for them: the log is incomplete." % plural(len(bad), "host")
        if not r["complete"]:
            return "No failure in this log, but it ends before the PLAY RECAP: the run was cut off or is still going."
        soft = [g for g in r["groups"] if g["bucket"] != "stopped"]
        return "The run succeeded%s." % (" (%s ignored or rescued, listed below)" % plural(len(soft), "failure") if soft else "")
    if not bad:
        return "The run stopped on the playbook itself: %s." % lower(stop[0]["title"]) if stop[0]["key"] != "no-hosts" else \
            "A play matched no hosts, so nothing was changed, although the exit code was 0."
    un = sum(1 for h in bad if hosts[h]["state"] == "unreachable")
    text = "%d of %s did not finish" % (len(bad), plural(len(hosts), "host"))
    if un:
        text += " (%d unreachable, %d failed)" % (un, len(bad) - un)
    top = sorted(stop, key=lambda g: -len(g["hosts"]))[0]
    if len(stop) == 1:
        text += ", all for one reason: %s." % lower(top["title"]) if len(bad) > 1 else ": %s." % lower(top["title"])
    else:
        text += ", for %d different reasons. Most hosts: %s (%s)." % (len(stop), lower(top["title"]), plural(len(top["hosts"]), "host")) \
            if len(top["hosts"]) > 1 else ", for %d different reasons." % len(stop)
    return text


def lower(title):
    return title if re.match(r"^(SSH|HTTP|TLS|Ansible|Docker|A Jinja)\b", title) else title[0].lower() + title[1:]


def render(analysis):
    out = ["# Ansible failure report", ""]
    for n, r in enumerate(analysis, 1):
        if len(analysis) > 1:
            out += ["## Run %d of %d: %s" % (n, len(analysis), cell(listing(r["plays"], 3) or "(stopped before the first play)")), ""]
        out += ["**Verdict:** " + mask(verdict(r)), ""]
        bad = [(h, v) for h, v in r["hosts"].items() if v["state"] != "ok"]
        if bad:
            out += ["| Host | Result | Stopped at | Changed before that |", "|---|---|---|---|"]
            for h, v in bad[:40]:
                out.append("| %s | %s | %s | %s |" % (cell(h), v["state"], cell(v["stopped_at"] or "-"), "-" if v["changed"] is None else v["changed"]))
            if len(bad) > 40:
                out.append("| %d more hosts | | | |" % (len(bad) - 40))
            good = len(r["hosts"]) - len(bad)
            out += ["", "%s finished without failure." % plural(good, "host") if good else "No host finished the run.", ""]
        stop = [g for g in r["groups"] if g["bucket"] == "stopped"]
        if stop:
            out += ["## What to fix" if len(analysis) == 1 else "### What to fix", ""]
        for i, g in enumerate(stop, 1):
            out += ["%s %d. %s%s" % ("###" if len(analysis) == 1 else "####", i, g["title"],
                                     ": `%s`" % g["subject"] if g["subject"] and len(g["subject"]) < 70 and g["key"] not in ("yaml", "no-hosts", "other") else ""), ""]
            if g["hosts"]:
                out.append("- **Hosts:** " + mask(listing(g["hosts"])))
            if g["tasks"]:
                out.append("- **Task:** " + mask(listing(g["tasks"], 4)))
            if g["origins"]:
                out.append("- **Where:** " + ", ".join("`%s`" % o for o in g["origins"][:4]))
            if g["items"]:
                out.append("- **Loop items:** " + listing(g["items"], 6))
            if g["evidence"]:
                out += ["- **Ansible said:**", "  ```"] + ["  " + l for l in g["evidence"]] + ["  ```"]
            out += ["- **Fix:** " + g["fix"], ""]
        soft = [g for g in r["groups"] if g["bucket"] != "stopped"]
        if soft:
            out += ["## Failures that did not stop the run" if len(analysis) == 1 else "### Failures that did not stop the run", "",
                    "| Task | Hosts | Cause | |", "|---|---|---|---|"]
            for g in soft[:40]:
                out.append("| %s | %s | %s%s | %s |" % (cell(listing(g["tasks"], 3)), cell(listing(g["hosts"], 4)), g["title"],
                                                         " (`%s`)" % cell(g["subject"]) if g["subject"] and len(g["subject"]) < 50 else "", g["bucket"]))
            out.append("")
        after = next_steps(r, bad, stop)
        if after:
            out += ["## After the fix" if len(analysis) == 1 else "### After the fix", ""] + after + [""]
    return "\n".join(out).rstrip() + "\n"


def next_steps(r, bad, stop):
    steps = []
    if any(g["key"] in ("yaml", "task-keys", "module-missing", "role-missing", "bad-keyword", "no-action") for g in stop):
        steps.append("- Check without touching a server: `ansible-playbook --syntax-check PLAYBOOK`.")
    if bad:
        names = [h for h, _ in bad]
        if len(names) <= 15:
            steps.append("- Run only the hosts that did not finish: add `--limit '%s'`." % ",".join(names))
        else:
            steps.append("- Run only the hosts that did not finish: set `retry_files_enabled = True`, then `--limit @PLAYBOOK.retry`.")
        if r["last_play_lost"]:
            steps.append("- **Later plays may be skipped.** Every host of the play `%s` failed, and Ansible ends the run there. If the playbook has plays after "
                         "it, run it without `--limit`, or their hosts are left out again." % mask(r["plays"][-1] if r["plays"] else "?"))
        half = [h for h, v in bad if v["changed"] and not v["handlers_ran"]]
        if half:
            steps.append("- **Handlers:** %s changed something before stopping, and no handler ran there. If one of those tasks has `notify`, "
                         "the next run sees no change and does not notify again, so the service keeps its old configuration. Restart it by hand, "
                         "or use `--force-handlers` from the start next time." % mask(listing(half)))
    if any(not v for v in [r["complete"]]):
        steps.append("- The log ends before the PLAY RECAP, so later failures may be missing.")
    return steps


def read_input(path):
    if path == "-":
        return sys.stdin.buffer.read().decode("utf-8", "replace")
    opener = gzip.open if path.endswith(".gz") else open
    with opener(path, "rb") as fh:
        raw = fh.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    return raw.decode("utf-8", "replace")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Explain why an ansible-playbook run failed, from its output.")
    ap.add_argument("logs", nargs="+", help="saved ansible-playbook output, plain or .gz; - reads stdin")
    ap.add_argument("--project", metavar="DIR", help="playbook folder: finds where variables are defined, typos, groups and requirements.yml (names only, never values)")
    ap.add_argument("--json", action="store_true", help="print JSON instead of Markdown")
    args = ap.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    hints = None
    if args.project:
        if not os.path.isdir(args.project):
            print("Not a folder: %s" % args.project, file=sys.stderr)
            return 2
        hints = scan_project(args.project)
    runs = []
    for path in args.logs:
        try:
            text = read_input(path)
        except (OSError, EOFError) as exc:
            print("Cannot read %s: %s" % (path, exc), file=sys.stderr)
            return 2
        found = parse(text)
        if not found:
            if re.search(r'^\s*"plays": \[', text, re.M):
                print("%s is output of the JSON callback. Run again with the default callback (unset ANSIBLE_STDOUT_CALLBACK)." % path, file=sys.stderr)
            else:
                print("%s is not ansible-playbook output: no PLAY, TASK, PLAY RECAP or ERROR lines found." % path, file=sys.stderr)
            return 2
        runs += found
    analysis = analyze(runs, hints)
    if args.json:
        print(json.dumps({"runs": [dict(r, verdict=mask(verdict(r))) for r in analysis]}, indent=2, ensure_ascii=False))
    else:
        sys.stdout.write(render(analysis))
    failed = problems(analysis) or any(v["state"] != "ok" for r in analysis for v in r["hosts"].values())
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
