# Fixes for common Ansible failures

## Become (sudo)

```yaml
# group_vars/all/vault.yml, encrypted with ansible-vault
ansible_become_password: "..."
```

Or passwordless sudo for the deploy user, in `/etc/sudoers.d/deploy` (check with `visudo -cf FILE`):

```
deploy ALL=(ALL) NOPASSWD: ALL
```

A task that becomes a user other than root needs the `acl` package on the target:

```yaml
- name: Install acl for become_user
  become: true
  ansible.builtin.package:
    name: acl
```

## SSH in CI

```bash
install -m 700 -d ~/.ssh
printf '%s\n' "$DEPLOY_KEY" > ~/.ssh/id_deploy    # the newline at the end matters
chmod 600 ~/.ssh/id_deploy
printf '%s\n' "$KNOWN_HOSTS" >> ~/.ssh/known_hosts
```

Create the `KNOWN_HOSTS` value once with `ssh-keyscan -H HOST` and compare the fingerprint on the server. Do not run
`ssh-keyscan` in every job: that accepts any key.

A server that was created or rebooted a moment ago:

```yaml
- hosts: new_servers
  gather_facts: false
  tasks:
    - ansible.builtin.wait_for_connection:
        timeout: 300
    - ansible.builtin.setup:
```

## Collections and roles in CI

```bash
ansible-galaxy collection install -r requirements.yml
ansible-galaxy role install -r requirements.yml
ansible-playbook --syntax-check -i inventory/production.ini site.yml
```

```yaml
# requirements.yml
collections:
  - name: community.docker
  - name: ansible.posix
```

`pip install ansible-core` brings no collections. `pip install ansible` brings the common ones.

## Undefined variables

See what a host really gets:

```bash
ansible-inventory -i INVENTORY --host web01
ansible-inventory -i INVENTORY --graph
```

- The file name in `group_vars/` must equal the group name.
- `group_vars/` is read next to the inventory file and next to the playbook, nowhere else.
- Fail early with a clear message instead of halfway through:

```yaml
- ansible.builtin.assert:
    that: db_host is defined
    fail_msg: Set db_host in group_vars for this environment
```

A result of a skipped task has no `stdout`:

```yaml
- ansible.builtin.command: cat /etc/release-id
  register: release_id
  when: is_managed | bool

- ansible.builtin.debug:
    msg: "{{ release_id.stdout }}"
  when: release_id is not skipped
```

ansible-core 2.19 and later require true or false in `when`: use `| bool`, `| length > 0` or a comparison.

## Vault

```bash
ansible-playbook site.yml --vault-password-file ~/.vault_pass
ansible-playbook site.yml --vault-id staging@~/.vault_staging --vault-id prod@~/.vault_prod
head -1 group_vars/all/vault.yml     # $ANSIBLE_VAULT;1.2;AES256;prod names the vault ID
```

## apt

```yaml
- name: Install nginx
  become: true
  ansible.builtin.apt:
    name: nginx
    update_cache: true
    cache_valid_time: 3600
    lock_timeout: 300      # waits for unattended-upgrades
```

## Commands

```yaml
- name: Check whether the user exists
  ansible.builtin.command: grep -q '^app:' /etc/passwd
  register: app_user
  changed_when: false
  failed_when: app_user.rc not in [0, 1]     # 1 means "not found", 2 is a real error
```

`command` and `shell` do not read `~/.bashrc`:

```yaml
- ansible.builtin.command: npm ci
  args:
    chdir: /srv/app
  environment:
    PATH: "/opt/node/bin:{{ ansible_facts['env']['PATH'] }}"
```

## Services and handlers

Refuse a broken config before it replaces the working one:

```yaml
- name: Write sshd config
  become: true
  ansible.builtin.template:
    src: sshd_config.j2
    dest: /etc/ssh/sshd_config
    mode: "0600"
    validate: /usr/sbin/sshd -t -f %s
  notify: Restart ssh
```

If a run stopped after a config file changed, the handler is lost: the next run reports the file as `ok` and does not
notify. Restart the service once by hand:

```bash
ansible web -i INVENTORY -b -m ansible.builtin.service -a "name=nginx state=restarted"
```

To prevent it, set `force_handlers: true` on the play, or run the handlers right after the config tasks:

```yaml
- ansible.builtin.meta: flush_handlers
```

Wait until an application answers:

```yaml
- ansible.builtin.uri:
    url: "http://127.0.0.1:{{ app_port }}/health"
  register: health
  until: health.status == 200
  retries: 20
  delay: 3
```
