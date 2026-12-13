---
name: ssh-connection-doctor
description: Finds why an SSH connection or login fails and says what to change, from output you already have - ssh -v/-vvv, scp, sftp or git errors, the server's auth.log, secure or journalctl lines, sshd_config or sshd -T, ~/.ssh/config, authorized_keys and .pub files, and namei -l or ls -la listings. Reports the stage that failed (name lookup, TCP, handshake, host key, login, session) and matches key fingerprints across client, authorized_keys and server log. Catches Permission denied (publickey) causes such as StrictModes ownership and modes, a key missing or wrapped in authorized_keys, AllowUsers, locked accounts and root refusals; Too many authentication failures; RSA SHA-1 and old-algorithm mismatches; changed or unknown host keys in CI; unreadable private keys (CRLF, libcrypto, permissions); refused, timed-out and reset connections, MaxStartups; Received message too long in sftp; nologin shells and refused port forwards. Use when ssh, scp, sftp, rsync or git over SSH fails.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# SSH Connection Doctor

`scripts/ssh_doctor.py` reads what you can copy from the client and the server, works out at which stage the
connection stopped, and lists the causes with the exact commands to fix them. Python 3.8+, standard library
only, no network calls. It never needs a private key or a password.

## What to collect

Each item is optional. The more you give, the more the script can cross-check.

| Item | How to get it |
|---|---|
| Client output | `ssh -vvv USER@HOST true 2> client.txt` (for git: `GIT_SSH_COMMAND="ssh -vvv" git fetch 2> client.txt`), or just the error text |
| Server log for the attempt | `sudo journalctl -u ssh -u sshd --since "10 min ago" > auth.txt`, or the tail of `/var/log/auth.log` (Debian, Ubuntu) or `/var/log/secure` (RHEL family) |
| Server configuration | `sudo sshd -T > sshd_T.txt` (effective values) or `/etc/ssh/sshd_config` |
| Keys on the server | `~USER/.ssh/authorized_keys` (public keys only) |
| Permissions | `namei -l ~USER/.ssh/authorized_keys > namei.txt`; on the client `ls -la ~/.ssh` |
| Client keys and config | `ssh-add -l`, the `.pub` files, `~/.ssh/config` |

The type of each file is detected from its content. Force it with a prefix when needed: `client:`, `server:`,
`sshd:`, `config:`, `authorized:`, `local:` or `listing:` (for example `authorized:keys.txt`). Never ask for or
paste private keys, passphrases or passwords.

## Steps

1. Run it on everything collected:
   ```bash
   python3 scripts/ssh_doctor.py client.txt auth.txt sshd_T.txt authorized_keys namei.txt
   ```
   Add `--user NAME` if no file shows the login name, `--client-ip ADDR` (your address as the server sees it)
   to check `from=` options, and `--json` for machine output. Exit codes: `0` nothing to fix, `1` problems found,
   `2` input not recognised.
2. Read the **Verdict** and the stage table: the first stage marked FAILED is where to work.
3. Read the **Keys** table: it shows each key fingerprint, whether the client offered it, which authorized_keys
   line lists it, and what the server log says about it.
4. Apply the fixes for the findings, errors first. Server-side fixes name the file and command; reload sshd with
   `sudo systemctl reload ssh` (Debian, Ubuntu) or `sudo systemctl reload sshd`.
5. Try again with `ssh -vvv` and re-run the script on the new output until the verdict says login worked.

Before changing sshd on a remote machine, keep the current session open and test from a second terminal, so a
mistake does not lock you out.

## What to output

The verdict, the failed stage, and for each finding the cause and the commands to run, errors first. If the
client output alone cannot show the reason (a plain Permission denied), say which server file to collect next.
`references/ssh-troubleshooting.md` has the message table, log locations, required modes, config precedence,
RSA/DSA history, cloud image user names and a CI recipe.

## Limits

- It reads the files given; it does not connect anywhere or run ssh.
- It knows OpenSSH messages (Linux, macOS, Windows OpenSSH) and common Git host replies. PuTTY, Dropbear, Tectia
  and appliance SSH servers word their errors differently, so fewer causes are recognised.
- Match blocks in sshd_config are reported but not evaluated; use `sshd -T -C user=...,host=...,addr=...` output
  for the values that apply to one login.
- Certificates (`TrustedUserCAKeys`, `AuthorizedPrincipalsFile`), Kerberos/GSSAPI, two-factor PAM modules and
  `AuthorizedKeysCommand` setups are not analysed beyond the log lines they produce.
