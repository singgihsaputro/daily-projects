---
name: ansible-failure-doctor
description: Explains why an ansible-playbook run failed, from the output you already have (terminal, CI job log or ansible.log). Groups hosts by cause and separates the failure that stopped the run from ignored and rescued ones. Covers UNREACHABLE (refused, timeout, DNS, host key, "Permission denied (publickey)"), "Missing sudo password" and other become errors, undefined variables and Jinja2 errors, "couldn't resolve module/action", missing roles, YAML and vault errors, wrong module options, apt locks, missing packages, services that do not start, "non-zero return code", and plays that match no hosts but still exit 0. With the playbook folder it also finds variable typos, variables set only for another group and collections missing from requirements.yml. Warns about lost handlers and skipped plays before you rerun with --limit. Use when a playbook prints "FAILED!", "UNREACHABLE!" or "ERROR!", or an Ansible CI job is red.
license: MIT
metadata:
  author: Singgih Rochmad Saputro
  version: "1.0"
---

# Ansible Failure Doctor

`scripts/ansible_doctor.py` reads saved `ansible-playbook` output and reports each cause with its hosts, task, file and
line, and fix. Python 3.8+, standard library only. It makes no network calls, does not run Ansible and changes nothing.

## What to collect

| Item | How to get it |
|---|---|
| The output of the failed run (required) | `ansible-playbook -i INVENTORY site.yml 2>&1 \| tee run.log`, the CI job log, or the file set as `log_path` in ansible.cfg |
| The playbook folder (optional) | the repository with `group_vars`, `roles`, the inventory and `requirements.yml`; pass it with `--project` |

Keep the log whole, up to `PLAY RECAP`: the recap tells which failures a `rescue` block handled. Do not ask for a new run
when a log exists. A new run changes servers.

## Steps

1. Run the script:
   ```bash
   python3 scripts/ansible_doctor.py run.log --project .
   ```
   Several logs, `.gz` files and `-` for stdin work too. `--json` prints JSON.
   Exit codes: `0` nothing stopped the run, `1` problems found, `2` input not recognised.
2. Read the **Verdict** and the host table. It shows where each host stopped and how many tasks had changed it by then.
3. Work through **What to fix**. Fix what affects the most hosts first. Causes on different hosts are independent;
   a host stops at its first failure, so another one may follow after the fix.
4. Open the file and line under **Where** and make the change. `references/fixes.md` has the YAML for the common ones:
   become, vault, undefined variables, apt locks, handlers, waiting for a service, and CI setup.
5. Look at **Failures that did not stop the run**. An ignored failure is often fine. Mention it when a later cause
   depends on it, such as a registered result without `stdout`.
6. Read **After the fix** before anyone runs the playbook again:
   - *Handlers*: a changed config file whose handler never ran needs a manual restart.
   - *Later plays*: `--limit` with only the failed hosts leaves out plays that never started.
7. Verify in this order. Ask the user before the last one, because it changes servers:
   ```bash
   ansible-playbook --syntax-check site.yml
   ansible-playbook -i INVENTORY site.yml --limit HOST --check --diff
   ansible-playbook -i INVENTORY site.yml --limit HOSTS
   ```

## What to output

The verdict in one sentence, then per cause: the hosts, the task with file and line, Ansible's own message, and the
exact change (the edited YAML, the inventory line or the command). End with the rerun command and any handler or
later-play warning. Say when a cause is a guess: "The task reported an error" means the script had only the message.

Do not suggest `ignore_errors: true`, `host_key_checking = False`, `validate_certs: false` or mode `0777` as a fix. They
hide the cause.

## Limits

- Reads the default output format, with JSON or YAML results, at any `-v` level. It does not read the output of the
  `json`, `minimal`, `oneline` or `dense` callbacks, nor AWX job events exported as JSON.
- Tested on real output of ansible-core 2.16 and 2.21. Other versions use the same layout, but a message with new wording may
  end up under "The task reported an error".
- The cause comes from the message text. For a service that does not start or a failing shell command, the real reason
  is on the server; the report names the command that shows it.
- `--project` matches names in YAML and INI files. It does not work out variable precedence, dynamic inventories or
  vault-encrypted files, and it never prints variable values.
- Passwords and tokens in commands and URLs are masked by pattern. Read the report before you share it.
- Windows (WinRM) and network-device modules get only general advice.
