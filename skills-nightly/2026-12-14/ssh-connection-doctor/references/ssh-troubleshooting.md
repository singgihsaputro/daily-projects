# SSH troubleshooting reference

## Where it stopped

| Stage | Client says | Usual causes |
|---|---|---|
| Name lookup | `Could not resolve hostname` | typo, wrong `HostName` for an alias, no DNS record yet, no DNS in a container |
| TCP connection | `Connection refused` | sshd not running, other port, `ListenAddress` on localhost only, firewall reject |
| | `Connection timed out` | security group or firewall drops the port, wrong IP, machine off, network blocks port 22 |
| | `No route to host` | host down, firewalld reject |
| SSH handshake | `kex_exchange_identification: Connection reset/closed` | MaxStartups throttling, fail2ban/sshguard ban, `/etc/hosts.deny`, not sshd on that port |
| | `banner exchange: ... invalid format` | the port speaks HTTP/TLS or another protocol |
| | `Unable to negotiate ... Their offer:` | old server or device (ssh-rsa, diffie-hellman-group1-sha1, CBC ciphers), or a client override |
| Host key check | `REMOTE HOST IDENTIFICATION HAS CHANGED` | server reinstalled, VM rebuilt, IP reused, or interception |
| | `Host key verification failed` | unknown host and no terminal to answer (CI, cron, git) |
| Login | `Permission denied (publickey)` | key not in authorized_keys, modes, wrong user, AllowUsers, locked account, SELinux, key not offered |
| | `Too many authentication failures` | more keys offered than MaxAuthTries (6 by default) |
| Session | `Received message too long` | a startup file prints text in non-interactive sessions (breaks sftp/scp) |
| | `This account is currently not available.` | the user's shell is nologin |
| | `open failed: administratively prohibited` | forwarding off on the server or jump host |

## Server logs

| System | Command |
|---|---|
| Debian, Ubuntu | `sudo journalctl -u ssh --since "10 min ago"` or `sudo tail -n 100 /var/log/auth.log` |
| RHEL, Rocky, Alma, Fedora, Amazon Linux | `sudo journalctl -u sshd --since "10 min ago"` or `sudo tail -n 100 /var/log/secure` |
| Alpine (OpenRC) | `/var/log/messages` |
| macOS (Remote Login) | `log show --last 10m --predicate 'process == "sshd"'` |
| Any, more detail | leave the running sshd alone and start a debug one on a spare port: `sudo /usr/sbin/sshd -d -p 2222`, then `ssh -p 2222 ...` |

`LogLevel VERBOSE` in sshd_config adds the fingerprint of each key tried and the authorized_keys line that matched.
`sudo sshd -T` prints the configuration sshd really uses; add `-C user=NAME,host=HOST,addr=IP` to apply Match blocks.

## Modes sshd accepts (StrictModes yes, the default)

sshd ignores authorized_keys unless the file, `~/.ssh` and the home directory are owned by the user or root and
are not writable by group or others. Debian and Ubuntu also accept group-writable paths when the group is the
user's own group with no other members. sshd reads the file with the user's rights.

```bash
sudo chown -R USER: ~USER/.ssh
chmod go-w ~USER            # 755 or 750
chmod 700 ~USER/.ssh
chmod 600 ~USER/.ssh/authorized_keys
namei -l ~USER/.ssh/authorized_keys   # shows every directory on the way
sudo restorecon -Rv ~USER/.ssh        # SELinux systems
```

On the client, private keys must not be readable by group or others (`chmod 600`), and `~/.ssh/config` must not
be writable by them. On Windows use `icacls KEY /inheritance:r` and `icacls KEY /grant:r "%USERNAME%:R"`.

## First value wins

- `~/.ssh/config`: for each option ssh uses the first value it finds, top to bottom. Put specific `Host` blocks
  first and `Host *` last. `IdentityFile`, `LocalForward` and similar options add up instead.
- sshd_config: most keywords keep their first value too. Ubuntu and Debian start the file with
  `Include /etc/ssh/sshd_config.d/*.conf`, so a cloud image's `50-cloud-init.conf` wins over lines further down.
  `AllowUsers`, `DenyUsers`, `AllowGroups`, `DenyGroups`, `Port`, `ListenAddress` and `HostKey` add up.
- Everything after a `Match` line belongs to that block until the next `Match`; put global settings above it.

## RSA, DSA and old servers

- OpenSSH 7.2 added rsa-sha2-256/512 signatures; 8.8 turned off ssh-rsa (SHA-1) by default on both sides.
  A new client and a server before 7.2 have no RSA signature in common; a new server rejects old clients'
  SHA-1 signatures (`userauth_pubkey: ... not in PubkeyAcceptedAlgorithms`).
- DSA (ssh-dss) is off since OpenSSH 7.0 and removed in 10.0. RSA keys under 1024 bits are refused since 9.1.
- Prefer Ed25519 keys (`ssh-keygen -t ed25519`); servers support them since OpenSSH 6.5.
- Per-host workaround for an old device: `HostKeyAlgorithms +ssh-rsa`, `PubkeyAcceptedAlgorithms +ssh-rsa`,
  `KexAlgorithms +diffie-hellman-group14-sha1` in its `Host` block only.

## Users on cloud images

ubuntu (Ubuntu), ec2-user (Amazon Linux, RHEL on AWS), admin (Debian on AWS), debian (Debian), fedora,
rocky, almalinux, centos, azureuser (Azure default), opc (Oracle Linux), bitnami (Bitnami images). Root logins
usually print `Please login as the user "..."`.

## CI and automation

```bash
install -m 700 -d ~/.ssh
printf '%s\n' "$SSH_PRIVATE_KEY" > ~/.ssh/deploy_key && chmod 600 ~/.ssh/deploy_key
printf '%s\n' "$SSH_KNOWN_HOSTS" >> ~/.ssh/known_hosts      # from: ssh-keyscan -t ed25519 HOST, checked once
ssh -o BatchMode=yes -o IdentitiesOnly=yes -i ~/.ssh/deploy_key USER@HOST true
```

`error in libcrypto` or `invalid format` while loading a key in CI almost always means the secret lost its line
breaks or final newline, or has CR characters. `ssh-keygen -y -f KEY` tests a key file.

## Other fixes that come up

- Ubuntu 22.10 and later start sshd from `ssh.socket`: after changing `Port`, run
  `sudo systemctl daemon-reload && sudo systemctl restart ssh.socket`.
- SELinux and a non-22 port: `sudo semanage port -a -t ssh_port_t -p tcp PORT`.
- Missing host keys after cloning an image: `sudo ssh-keygen -A`, then restart sshd.
- Idle disconnects: `ServerAliveInterval 30` and `ServerAliveCountMax 4` on the client.
- Git hosts on port 443 when 22 is blocked: ssh.github.com, altssh.gitlab.com, altssh.bitbucket.org with `Port 443`.
- `ssh -G HOST` prints the options ssh will use for a host after reading every config file.
